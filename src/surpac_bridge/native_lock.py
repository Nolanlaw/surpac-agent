"""One on-disk writer lock shared by historical jobs and session commands.

This coordinates our own writers; it does not lock Surpac's human interface.
Uncertain operations retain their lock until their owner reconciles them.
"""
from __future__ import annotations

import json
import ctypes
from ctypes import wintypes as W
import hashlib
import os
from pathlib import Path
import re
from uuid import uuid4


def _exited_identity(kernel, pid, start_time):
    """Access denied is unknown, never evidence that a native process exited."""
    kernel.OpenProcess.argtypes = [W.DWORD, W.BOOL, W.DWORD]
    kernel.OpenProcess.restype = W.HANDLE
    kernel.WaitForSingleObject.argtypes = [W.HANDLE, W.DWORD]
    kernel.WaitForSingleObject.restype = W.DWORD
    kernel.GetProcessTimes.argtypes = [W.HANDLE] + [ctypes.POINTER(ctypes.c_ulonglong)] * 4
    kernel.GetProcessTimes.restype = W.BOOL
    handle = kernel.OpenProcess(0x100000 | 0x1000, False, pid)
    if not handle:
        return 'PID_ABSENT' if ctypes.get_last_error() == 87 else None
    try:
        times = [ctypes.c_ulonglong() for _ in range(4)]
        if not kernel.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
            return None
        if times[0].value != start_time:
            return 'ORIGINAL_PROCESS_GENERATION_EXITED'
        return 'PROCESS_SIGNALED' if kernel.WaitForSingleObject(handle, 0) == 0 else None
    finally:
        kernel.CloseHandle(handle)


def _lock_file_api():
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    for name, args, result in (
        ('CreateFileW', [W.LPCWSTR, W.DWORD, W.DWORD, ctypes.c_void_p, W.DWORD, W.DWORD, W.HANDLE], W.HANDLE),
        ('ReadFile', [W.HANDLE, ctypes.c_void_p, W.DWORD, ctypes.POINTER(W.DWORD), ctypes.c_void_p], W.BOOL),
        ('SetFileInformationByHandle', [W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.DWORD], W.BOOL),
        ('CloseHandle', [W.HANDLE], W.BOOL),
    ):
        function = getattr(kernel, name)
        function.argtypes, function.restype = args, result
    return kernel


def _open_lock_handle(kernel, path):
    return kernel.CreateFileW(str(path), 0x80000000 | 0x10000, 0, None, 3, 0x200000, None)


def _mark_lock_for_deletion(kernel, handle):
    disposition = W.BOOL(True)
    return kernel.SetFileInformationByHandle(handle, 4, ctypes.byref(disposition), ctypes.sizeof(disposition))


def _reclaim_exited_read(project, path, previous):
    """Reclaim only the legacy read-only lock of an exited owned session.

    The Windows handle excludes replacement while checking the exact record.
    Delete disposition addresses that handle, not a potentially replaced path.
    Native command, GUI, malformed, live and inaccessible owners stay intact.
    """
    if (os.name != 'nt' or set(previous) != {'run_id', 'token', 'session_id'}
            or not re.fullmatch(r'sr-[0-9a-f]{32}', str(previous.get('run_id')))
            or previous['token'] != previous['run_id']
            or not re.fullmatch(r'sp-[0-9a-f]{24}', str(previous.get('session_id')))):
        return False
    project = Path(project).resolve()
    binding_path = project / 'runs/surpac-session' / previous['session_id'] / 'binding.json'
    if not binding_path.resolve().is_relative_to(project) or path.resolve() != path.absolute():
        return False
    try:
        binding_bytes = binding_path.read_bytes()
        binding = json.loads(binding_bytes)
        identity = binding['identity']
        pid, start_time = identity['pid'], int(identity['start_time'])
        if (binding.get('owned') is not True or binding.get('session_id') != previous['session_id']
                or not Path(binding['cwd']).resolve().is_relative_to(project)
                or type(pid) is not int or pid <= 0 or start_time <= 0):
            return False
    except (OSError, ValueError, TypeError, KeyError):
        return False
    kernel = _lock_file_api()
    handle = _open_lock_handle(kernel, path)
    if handle == ctypes.c_void_p(-1).value:
        return False
    try:
        buffer, count = ctypes.create_string_buffer(4097), W.DWORD()
        if not kernel.ReadFile(handle, buffer, len(buffer), ctypes.byref(count), None) or count.value > 4096:
            return False
        raw = buffer.raw[:count.value]
        if json.loads(raw) != previous:
            return False
        reason = _exited_identity(kernel, pid, start_time)
        if not reason or binding_path.read_bytes() != binding_bytes:
            return False
        directory = project / 'runs/native-read-recovery'
        if not directory.resolve().is_relative_to(project):
            return False
        directory.mkdir(exist_ok=True)
        evidence = directory / (uuid4().hex + '.json')
        record = dict(state='EXITED_READ_RECOVERY_PREPARED', previous_owner=previous,
            previous_sha256=hashlib.sha256(raw).hexdigest(), binding_sha256=hashlib.sha256(binding_bytes).hexdigest(),
            native_pid=pid, native_start_time=str(start_time), exit_evidence=reason,
            native_commands_replayed=False)
        evidence.write_text(json.dumps(record, indent=2), encoding='utf8')
        if not _mark_lock_for_deletion(kernel, handle):
            return False
    except (OSError, ValueError, TypeError):
        return False
    finally:
        kernel.CloseHandle(handle)
    record['state'] = 'EXITED_READ_RECLAIMED'
    evidence.write_text(json.dumps(record, indent=2), encoding='utf8')
    return True


def acquire_native_lock(project: Path, owner: dict) -> dict:
    if not isinstance(owner.get("run_id"), str) or not owner["run_id"]:
        raise ValueError("Native lock requires a run_id")
    path = Path(project) / "runs/.native.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        stream = path.open("x", encoding="utf-8")
    except FileExistsError as error:
        try:
            current = json.loads(path.read_text(encoding='utf8'))
        except (OSError, ValueError):
            raise FileExistsError('Native writer state is busy or uncertain; preserve and reconcile its existing owner before a new operation') from error
        if not isinstance(current,dict):
            raise FileExistsError('Native writer record is not a valid owner map; preserve and reconcile it before another operation') from error
        if _reclaim_exited_read(project, path, current):
            return acquire_native_lock(project, owner)
        if isinstance(current.get('run_id'), str) and current['run_id'].startswith('gui-'):
            raise FileExistsError('NATIVE_CONTROL_LEASE_ACTIVE: finish the current form/function, call surpac_controls_observe, '
                                  'then surpac_controls_end with session_id and that final observation_id before native readback or saving. '
                                  'The existing lease is preserved; do not replay the native function.') from error
        raise FileExistsError('Native writer is busy; reconcile the existing job before another native operation. The existing lock is preserved.') from error
    with stream:
        json.dump(owner, stream, ensure_ascii=True, allow_nan=False)
        stream.flush()
    return dict(owner)


def _matches_owner(raw, run_id, token):
    owner = json.loads(raw)
    if not isinstance(owner, dict) or not isinstance(owner.get('run_id'), str) or not owner['run_id']:
        raise ValueError('Native lock has no valid owner')
    return owner['run_id'] == run_id and (token is None or owner.get('token') == token)


def _release_windows_lock(path, run_id, token):
    message = 'Native lock cannot be read; preserve it for reconciliation'
    kernel = _lock_file_api()
    handle = _open_lock_handle(kernel, path)
    if handle == ctypes.c_void_p(-1).value:
        error = ctypes.get_last_error()
        if error in (2, 3, 32, 303):  # Missing, shared by another owner, or delete pending.
            return False
        raise ValueError(message) from ctypes.WinError(error)
    try:
        buffer, count = ctypes.create_string_buffer(4096), W.DWORD()
        raw = bytearray()
        while True:
            if not kernel.ReadFile(handle, buffer, len(buffer), ctypes.byref(count), None):
                raise ValueError(message) from ctypes.WinError(ctypes.get_last_error())
            raw.extend(buffer.raw[:count.value])
            if count.value < len(buffer):
                break
        try:
            matches = _matches_owner(raw, run_id, token)
        except ValueError as error:
            raise ValueError(message) from error
        if not matches:
            return False
        if not _mark_lock_for_deletion(kernel, handle):
            raise ctypes.WinError(ctypes.get_last_error())
        return True
    finally:
        kernel.CloseHandle(handle)


def release_native_lock(project: Path, run_id: str, token: str | None = None) -> bool:
    path = Path(project) / "runs/.native.lock"
    if os.name == 'nt':
        return _release_windows_lock(path, run_id, token)
    if not path.exists():
        return False
    try:
        matches = _matches_owner(path.read_text(encoding="utf-8"), run_id, token)
    except (OSError, ValueError) as error:
        raise ValueError("Native lock cannot be read; preserve it for reconciliation") from error
    if not matches:
        return False
    path.unlink()
    return True
