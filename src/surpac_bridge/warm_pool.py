"""Licence-bounded warm pool. A write lease permanently retires its process."""

from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass
import math
from pathlib import Path
import tempfile
import threading
import time
from typing import Protocol


class WarmPoolError(RuntimeError):
    pass


@dataclass(frozen=True)
class WarmLaunch:
    workspace: Path
    argv: tuple[str, ...] = ('-nosplash', '-noddraw')
    private: bool = True


class WarmProcess(Protocol):
    def wait_ready(self, timeout: float) -> bool: ...
    def is_alive(self) -> bool: ...
    def destroy(self, timeout: float) -> None: ...


@dataclass(eq=False)
class _Slot:
    state: str = 'starting'
    workspace: tempfile.TemporaryDirectory | None = None
    child: WarmProcess | None = None
    expires: float = 0.0


class WarmLease:
    def __init__(self, pool, slot, *, write, started, reused):
        self._pool, self._slot = pool, slot
        self._dirty = write
        self._released = False
        self.reused = reused
        self.acquire_to_ready_ms = (time.monotonic() - started) * 1000

    @property
    def child(self):
        if self._released:
            raise WarmPoolError('The process lease has ended')
        return self._slot.child

    @property
    def workspace(self):
        if self._released:
            raise WarmPoolError('The process lease has ended')
        return Path(self._slot.workspace.name)

    def mark_dirty(self):
        # Call before submitting any possibly state-changing work.
        with self._pool._changed:
            if self._released:
                raise WarmPoolError('The process lease has ended')
            self._dirty = True

    def release(self):
        self._pool._release(self)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        if exc_type is not None:
            self.mark_dirty()
        self.release()


class WarmPoolSupervisor:
    """Trusted launcher and GemcomSharedMemoryDSCheck probe are deployment adapters.

    The launcher receives an empty private directory and returns only an owned
    child. The probe checks for licence headroom before a new child starts.
    No process is launched by constructing the supervisor.
    """

    def __init__(self, workspace_root, launcher, *, licence_limit, gemcom_probe,
                 idle_timeout_sec=60.0, destroy_timeout_sec=5.0):
        if (type(licence_limit) is not int or licence_limit < 1
                or not callable(launcher) or not callable(gemcom_probe)
                or any(not math.isfinite(value) or value <= 0 for value in (idle_timeout_sec, destroy_timeout_sec))):
            raise ValueError('Supply a launcher, licence limit, Gemcom probe and positive timeouts')
        self.root = Path(workspace_root).resolve(strict=True)
        if not self.root.is_dir():
            raise ValueError('Select an owned warm-pool directory')
        self._launch, self._gemcom_probe = launcher, gemcom_probe
        self._limit, self._idle_timeout, self._destroy_timeout = licence_limit, idle_timeout_sec, destroy_timeout_sec
        self._slots = set()
        self._changed = threading.Condition()
        self._start_lock = threading.Lock()
        self._closed = False
        self._reaper = None

    def status(self):
        with self._changed:
            counts = {state: 0 for state in ('starting', 'leased', 'idle', 'retiring', 'quarantined')}
            for slot in self._slots:
                counts[slot.state] += 1
            return dict(closed=self._closed, licence_limit=self._limit, processes=len(self._slots), **counts)

    def _checkout(self, deadline):
        with self._changed:
            while not self._closed:
                now = time.monotonic()
                if deadline <= now:
                    break
                for slot in self._slots:
                    if slot.state == 'idle' and now < slot.expires:
                        if self._verified_live(slot):
                            slot.state = 'leased'
                            return slot, True
                        slot.expires = now
                        self._changed.notify_all()
                if len(self._slots) < self._limit:
                    slot = _Slot()
                    self._slots.add(slot)
                    if self._reaper is None:
                        self._reaper = threading.Thread(target=self._reap, name='surpac-warm-pool', daemon=True)
                        self._reaper.start()
                    return slot, False
                self._changed.wait(deadline - now)
        raise WarmPoolError('No licence-bounded warm slot became available')

    def acquire(self, *, mode='read', timeout_sec=30.0):
        if mode not in ('read', 'write') or not math.isfinite(timeout_sec) or timeout_sec <= 0:
            raise ValueError('Specify read or write mode and a positive acquisition timeout')
        started = time.monotonic()
        deadline = started + timeout_sec
        slot, reused = self._checkout(deadline)
        if not reused:
            try:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not self._start_lock.acquire(timeout=remaining):
                    raise WarmPoolError('Timed out before the licence probe could start')
                try:
                    if self._closed or self._gemcom_probe() is not True:
                        raise WarmPoolError('GemcomSharedMemoryDSCheck did not confirm licence headroom')
                    if time.monotonic() >= deadline:
                        raise WarmPoolError('Licence probe exhausted the acquisition deadline')
                    slot.workspace = tempfile.TemporaryDirectory(dir=self.root, prefix='surpac-warm-')
                    slot.child = self._launch(WarmLaunch(Path(slot.workspace.name)))
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not slot.child.wait_ready(remaining) or not slot.child.is_alive():
                        raise WarmPoolError('Private process did not become ready')
                finally:
                    self._start_lock.release()
                with self._changed:
                    if self._closed or deadline <= time.monotonic():
                        raise WarmPoolError('The warm pool closed or the acquisition deadline expired')
                    slot.state = 'leased'
            except BaseException:
                with self._changed:
                    slot.state = 'retiring'
                self._destroy(slot)
                raise
        return WarmLease(self, slot, write=mode == 'write', started=started, reused=reused)

    def prewarm(self, count=1, *, timeout_sec=30.0):
        if type(count) is not int or not 1 <= count <= self._limit or not math.isfinite(timeout_sec) or timeout_sec <= 0:
            raise ValueError('Prewarm count must fit the licence limit and a positive timeout')
        deadline = time.monotonic() + timeout_sec
        times = []
        with ExitStack() as leases:
            for _ in range(count):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise WarmPoolError('Prewarm acquisition deadline expired')
                lease = leases.enter_context(self.acquire(timeout_sec=remaining))
                times.append(lease.acquire_to_ready_ms)
        return tuple(times)

    @staticmethod
    def _verified_live(slot):
        try:
            return slot.child.is_alive() is True
        except Exception:
            return False

    def _release(self, lease):
        with self._changed:
            if lease._released:
                return
            lease._released = True
            slot = lease._slot
            if not lease._dirty and not self._closed and self._verified_live(slot):
                slot.state, slot.expires = 'idle', time.monotonic() + self._idle_timeout
                self._changed.notify_all()
                return
            slot.state = 'retiring'
        if not self._destroy(slot):
            raise WarmPoolError('The retiring process remains quarantined and consumes a licence slot')

    def _destroy(self, slot):
        try:
            if slot.child is not None:
                if slot.child.is_alive():
                    slot.child.destroy(self._destroy_timeout)
                if slot.child.is_alive():
                    raise WarmPoolError('Process exit is unconfirmed')
            if slot.workspace is not None:
                slot.workspace.cleanup()
        except Exception:
            with self._changed:
                slot.state, slot.expires = 'quarantined', time.monotonic() + self._destroy_timeout
                self._changed.notify_all()
            return False
        with self._changed:
            self._slots.remove(slot)
            self._changed.notify_all()
        return True

    def _reap(self):
        while True:
            with self._changed:
                if self._closed and not self._slots:
                    return
                candidates = [slot for slot in self._slots if slot.state in ('idle', 'quarantined')]
                now = time.monotonic()
                due = [slot for slot in candidates if slot.expires <= now or (self._closed and slot.state == 'idle')]
                if not due:
                    deadline = min((slot.expires for slot in candidates), default=None)
                    self._changed.wait(None if deadline is None else max(0.0, deadline - now))
                    continue
                for slot in due:
                    slot.state = 'retiring'
            for slot in due:
                self._destroy(slot)

    def close(self):
        """Reject new acquisitions and drain idle slots; active leases retire on release."""
        with self._changed:
            self._closed = True
            self._changed.notify_all()
            reaper = self._reaper
        if reaper is not None:
            reaper.join(self._destroy_timeout)
