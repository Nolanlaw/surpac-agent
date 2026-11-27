"""Durable dispatch records, process generations and workspace publication."""
from __future__ import annotations

from contextlib import contextmanager
import ctypes
from ctypes import wintypes as W
import json
import os
from pathlib import Path
import shutil
import tempfile
import time

PREPARED = 'PREPARED'
DISPATCHING = 'DISPATCHING'
NATIVE_RETURNED = 'NATIVE_RETURNED'
VERIFYING = 'VERIFYING'
COMMITTED = 'COMMITTED'
OUTCOME_UNKNOWN = 'OUTCOME_UNKNOWN'
RECONCILING = 'RECONCILING'
VERIFIED_PARTIAL = 'VERIFIED_PARTIAL'
QUARANTINED = 'QUARANTINED'
CANCEL_REQUESTED = 'CANCEL_REQUESTED'
CANCELLED_CONFIRMED = 'CANCELLED_CONFIRMED'
NOT_SUBMITTED = 'NOT_SUBMITTED'


def atomic_write_json(path, payload):
    """Flush a complete record before replacing the previous one."""
    path = Path(path)
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf8', dir=path.parent,
                                     prefix='.j-', delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(payload, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            for attempt in range(5):
                try:
                    os.replace(temporary, path)
                    return
                except PermissionError:
                    # Windows readers can briefly deny replacement.
                    if os.name != 'nt' or attempt == 4:
                        raise
                    time.sleep(0.02 * (attempt + 1))
        finally:
            stream.close()
            temporary.unlink(missing_ok=True)


@contextmanager
def interprocess_lock(path):
    """Hold an OS file lock which is released even if the writer exits."""
    with Path(path).open('a+b') as stream:
        if os.name == 'nt':
            import msvcrt
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        yield


def _process_api():
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    for name, args, result in (
        ('OpenProcess', [W.DWORD, W.BOOL, W.DWORD], W.HANDLE),
        ('GetProcessTimes', [W.HANDLE] + [ctypes.POINTER(W.FILETIME)] * 4, W.BOOL),
        ('WaitForSingleObject', [W.HANDLE, W.DWORD], W.DWORD),
        ('CloseHandle', [W.HANDLE], W.BOOL),
    ):
        function = getattr(kernel, name)
        function.argtypes, function.restype = args, result
    return kernel


def _creation_time(kernel, handle):
    times = [W.FILETIME() for _ in range(4)]
    if kernel.GetProcessTimes(handle, *(ctypes.byref(value) for value in times)):
        return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
    return None


def _valid_pid(pid):
    return type(pid) is int and 0 < pid < 2 ** 32


def read_process_start_time(pid):
    """Return the Windows process creation FILETIME, or None if unavailable."""
    if os.name != 'nt' or not _valid_pid(pid):
        return None
    kernel = _process_api()
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return None
    try:
        return _creation_time(kernel, handle)
    finally:
        kernel.CloseHandle(handle)


def process_generation_alive(pid, start_time=None):
    """Return True for a live generation, False for exit, or None if uncertain."""
    if not _valid_pid(pid):
        return False
    if os.name != 'nt':
        try:
            os.kill(pid, 0)
            return True if start_time is None else None
        except ProcessLookupError:
            return False
        except OSError:
            return None
    kernel = _process_api()
    handle = kernel.OpenProcess(0x100000 | 0x1000, False, pid)
    if not handle:
        return False if ctypes.get_last_error() == 87 else None
    try:
        if start_time is not None:
            actual = _creation_time(kernel, handle)
            if actual is None:
                return None
            if actual != int(start_time):
                return False
        state = kernel.WaitForSingleObject(handle, 0)
        return {0: False, 258: True}.get(state)
    finally:
        kernel.CloseHandle(handle)


class WorkspaceGenerationPublisher:
    """Copy a quiescent source and publish its successor under a process-shared CAS."""

    def __init__(self, root):
        self.root = Path(root).resolve()
        self.generations = self.root / 'generations'
        self.pointer = self.root / 'current_generation.json'

    @property
    def current_generation(self):
        try:
            with self.pointer.open(encoding='utf8') as stream:
                value = json.load(stream)['current_generation']
        except FileNotFoundError:
            return 0
        if type(value) is not int or value < 1 or not (self.generations / str(value)).is_dir():
            raise ValueError('Invalid workspace generation pointer')
        return value

    @contextmanager
    def _publication_lock(self):
        self.generations.mkdir(parents=True, exist_ok=True)
        with interprocess_lock(self.root / '.publish.lock'):
            yield

    @staticmethod
    def _reject_links(directory, names):
        for name in names:
            entry = Path(directory) / name
            if entry.is_symlink() or os.path.isjunction(entry):
                raise ValueError(f'Workspace generations require regular files and directories: {entry}')
        return []

    def create_generation(self, source, generation):
        """Copy a work directory into the next numbered generation using real files."""
        if type(generation) is not int or generation <= 0:
            raise ValueError('Use a positive workspace generation number')
        source = Path(source).resolve(strict=True)
        if self.generations.is_relative_to(source):
            raise ValueError('Generation storage cannot be copied into itself')
        self.generations.mkdir(parents=True, exist_ok=True)
        target = self.generations / str(generation)
        with tempfile.TemporaryDirectory(dir=self.generations, prefix='.copy-') as staging:
            copied = Path(staging) / 'workspace'
            shutil.copytree(source, copied, ignore=self._reject_links)
            with self._publication_lock():
                if generation != self.current_generation + 1:
                    raise ValueError('Only the successor of the current workspace generation can be prepared')
                if target.exists():
                    raise FileExistsError(target)
                copied.rename(target)
        return target

    def publish(self, generation, expected_generation):
        """Advance to a prepared successor only if the current pointer equals the expected one."""
        if (type(generation) is not int or type(expected_generation) is not int
                or expected_generation < 0 or generation != expected_generation + 1):
            return False
        with self._publication_lock():
            if self.current_generation != expected_generation or not (self.generations / str(generation)).is_dir():
                return False
            atomic_write_json(self.pointer, {'current_generation': generation})
            return True
