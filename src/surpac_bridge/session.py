"""Bounded client for one discovered Surpac 2020 Remote Control session.

The RCTL transport is intentionally private to trusted bridge code. Callers
must build registered dispatcher scripts; this module is not an arbitrary Tcl
execution API.
"""
from __future__ import annotations

import ctypes
import locale
import os
import socket
import struct
import time
from dataclasses import dataclass
from pathlib import Path

from .native import SURPAC_EXE
from .file_fingerprints import FileFingerprintCache


_SHARED_MEMORY_SIZE = 88
_SHARED_MEMORY_NAME = "GemcomSharedMemory{}"
_FILE_MAP_READ = 0x0004
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_TH32CS_SNAPPROCESS = 0x00000002
_TCP_TABLE_OWNER_PID_ALL = 5
_TCP_STATE_LISTEN = 2
_ERROR_INSUFFICIENT_BUFFER = 122
_LOOPBACK = "127.0.0.1"
_REQUEST_PREFIX = b"RCTL\nTCLSCRIPTBEGIN\n"
_REQUEST_SUFFIX = b"\nTCLSCRIPTEND\n"
_RESULT_PREFIX = b"TCLRESULTBEGIN\n"
_RESULT_SUFFIX = b"TCLRESULTEND\n"
_executable_fingerprints = FileFingerprintCache()


class SessionIdentityError(RuntimeError):
    """The discovered process, mapping, or listening socket is no longer bound."""


class SharedMemoryFormatError(ValueError):
    """The native session mapping does not match the observed 2020 layout."""


class ResponseTooLargeError(RuntimeError):
    """The native response exceeded the configured byte bound."""


class SessionProtocolError(RuntimeError):
    """The RCTL exchange did not complete with a valid textual response."""


@dataclass(frozen=True)
class SessionIdentity:
    """A specific Surpac process generation and its loopback RCTL listener."""

    session_id: str
    pid: int
    start_time: int
    executable: str
    version: str
    port: int
    project_root: str | None = None
    owned: bool = False


@dataclass(frozen=True)
class SharedMemoryInfo:
    product: str
    version: str
    port: int


def parse_shared_memory(raw: bytes) -> SharedMemoryInfo:
    """Parse only the observed 88-byte Surpac block (port at byte 84)."""
    if not isinstance(raw, bytes) or len(raw) != _SHARED_MEMORY_SIZE:
        raise SharedMemoryFormatError("Expected an exact 88-byte shared-memory block")

    read_u32 = lambda offset: struct.unpack_from("<I", raw, offset)[0]
    if read_u32(0) != _SHARED_MEMORY_SIZE:
        raise SharedMemoryFormatError("Unknown shared-memory size field")
    if read_u32(4) != 1:
        raise SharedMemoryFormatError("Unknown shared-memory block identifier")

    product_field = raw[8:72]
    product_bytes = product_field.split(b"\0", 1)[0]
    try:
        product = product_bytes.decode("ascii", "strict")
    except UnicodeDecodeError as error:
        raise SharedMemoryFormatError("Shared-memory product name is not ASCII") from error
    if product != "Surpac":
        raise SharedMemoryFormatError("Shared-memory mapping is not a Surpac session")

    major, minor, maintenance, port = (read_u32(offset) for offset in (72, 76, 80, 84))
    if major == 0:
        raise SharedMemoryFormatError("Shared-memory version is invalid")
    if not 1 <= port <= 65535:
        raise SharedMemoryFormatError("Shared-memory RCTL port is outside the TCP port range")
    return SharedMemoryInfo(product=product, version=f"{major}.{minor}.{maintenance}", port=port)


def encode_request(script: str) -> bytes:
    """Encode one UTF-8 RCTL frame and reject payloads that break its terminator."""
    if not isinstance(script, str):
        raise TypeError("RCTL script must be a string")
    if "\0" in script:
        raise ValueError("RCTL script cannot contain NUL bytes")
    if "TCLSCRIPTEND" in script or "TCLSCRIPTBEGIN" in script:
        raise ValueError("RCTL script cannot contain protocol frame markers")
    return _REQUEST_PREFIX + script.encode("utf-8", "strict") + _REQUEST_SUFFIX


def tcl_utf8_hex_argument(value: str) -> str:
    """Return a Tcl 8.5 expression that reconstructs ``value`` from safe hex.

    The generated expression contains only fixed Tcl syntax and hexadecimal
    digits; user data is never interpolated as Tcl source.
    """
    if not isinstance(value, str):
        raise TypeError("Tcl data argument must be a string")
    encoded = value.encode("utf-8", "strict").hex()
    return f"[encoding convertfrom utf-8 [binary format H* {{{encoded}}}]]"


def _canonical_path(path: str | Path) -> str:
    return os.path.normcase(os.path.normpath(str(Path(path).resolve(strict=True))))


def _same_path(left: str | Path, right: str | Path) -> bool:
    try:
        return _canonical_path(left) == _canonical_path(right)
    except OSError:
        return False


def _sha256_file(path: str | Path) -> str:
    return _executable_fingerprints.read(path)[1]


def _session_id(pid: int, start_time: int, executable_fingerprint: str, version: str, port: int) -> str:
    # Keep the executable fingerprint in this immutable identity token so it
    # can be checked again on every request without expanding the public record.
    return f"surpac-rctl-v1:{pid}:{start_time}:{executable_fingerprint}:{version}:{port}"


class _ProcessEntry32W(ctypes.Structure):
    _fields_ = (
        ("dwSize", ctypes.c_ulong),
        ("cntUsage", ctypes.c_ulong),
        ("th32ProcessID", ctypes.c_ulong),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", ctypes.c_ulong),
        ("cntThreads", ctypes.c_ulong),
        ("th32ParentProcessID", ctypes.c_ulong),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", ctypes.c_ulong),
        ("szExeFile", ctypes.c_wchar * 260),
    )


def _enumerate_process_ids(executable_name: str | None = None) -> list[int]:
    """Enumerate PIDs with the Windows Toolhelp API; no psutil dependency."""
    if os.name != "nt":
        return []

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateToolhelp32Snapshot.argtypes = (ctypes.c_ulong, ctypes.c_ulong)
    kernel.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    kernel.Process32FirstW.argtypes = (ctypes.c_void_p, ctypes.POINTER(_ProcessEntry32W))
    kernel.Process32FirstW.restype = ctypes.c_int
    kernel.Process32NextW.argtypes = (ctypes.c_void_p, ctypes.POINTER(_ProcessEntry32W))
    kernel.Process32NextW.restype = ctypes.c_int
    kernel.CloseHandle.argtypes = (ctypes.c_void_p,)
    kernel.CloseHandle.restype = ctypes.c_int

    snapshot = kernel.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    invalid_handle = ctypes.c_void_p(-1).value
    if not snapshot or snapshot == invalid_handle:
        raise OSError(ctypes.get_last_error(), "CreateToolhelp32Snapshot failed")
    try:
        entry = _ProcessEntry32W()
        entry.dwSize = ctypes.sizeof(entry)
        if not kernel.Process32FirstW(snapshot, ctypes.byref(entry)):
            return []
        expected_name = executable_name.casefold() if executable_name else None
        matches: list[int] = []
        while True:
            if expected_name is None or entry.szExeFile.casefold() == expected_name:
                matches.append(int(entry.th32ProcessID))
            entry.dwSize = ctypes.sizeof(entry)
            if not kernel.Process32NextW(snapshot, ctypes.byref(entry)):
                break
        return matches
    finally:
        kernel.CloseHandle(snapshot)


def _process_identity(pid: int) -> tuple[int, int, str] | None:
    """Return PID, creation FILETIME ticks, and image path for one process."""
    if os.name != "nt":
        return None

    class _FileTime(ctypes.Structure):
        _fields_ = (("low", ctypes.c_ulong), ("high", ctypes.c_ulong))

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong)
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.QueryFullProcessImageNameW.argtypes = (
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.POINTER(ctypes.c_wchar),
        ctypes.POINTER(ctypes.c_ulong),
    )
    kernel.QueryFullProcessImageNameW.restype = ctypes.c_int
    kernel.GetProcessTimes.argtypes = (
        ctypes.c_void_p,
        ctypes.POINTER(_FileTime),
        ctypes.POINTER(_FileTime),
        ctypes.POINTER(_FileTime),
        ctypes.POINTER(_FileTime),
    )
    kernel.GetProcessTimes.restype = ctypes.c_int
    kernel.CloseHandle.argtypes = (ctypes.c_void_p,)
    kernel.CloseHandle.restype = ctypes.c_int

    handle = kernel.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, 0, pid)
    if not handle:
        return None
    try:
        image_path = ctypes.create_unicode_buffer(32768)
        path_length = ctypes.c_ulong(len(image_path))
        if not kernel.QueryFullProcessImageNameW(handle, 0, image_path, ctypes.byref(path_length)):
            return None
        creation, exit_time, kernel_time, user_time = (_FileTime() for _ in range(4))
        if not kernel.GetProcessTimes(
            handle,
            ctypes.byref(creation),
            ctypes.byref(exit_time),
            ctypes.byref(kernel_time),
            ctypes.byref(user_time),
        ):
            return None
        start_time = (int(creation.high) << 32) | int(creation.low)
        return int(pid), start_time, image_path.value
    finally:
        kernel.CloseHandle(handle)


def _read_shared_memory(pid: int) -> SharedMemoryInfo:
    """Read the process-named Surpac mapping and parse its observed 88 bytes."""
    if os.name != "nt":
        raise OSError("Surpac shared-memory discovery is available only on Windows")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenFileMappingW.argtypes = (ctypes.c_ulong, ctypes.c_int, ctypes.c_wchar_p)
    kernel.OpenFileMappingW.restype = ctypes.c_void_p
    kernel.MapViewOfFile.argtypes = (
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.c_ulong,
        ctypes.c_ulong,
        ctypes.c_size_t,
    )
    kernel.MapViewOfFile.restype = ctypes.c_void_p
    kernel.UnmapViewOfFile.argtypes = (ctypes.c_void_p,)
    kernel.UnmapViewOfFile.restype = ctypes.c_int
    kernel.CloseHandle.argtypes = (ctypes.c_void_p,)
    kernel.CloseHandle.restype = ctypes.c_int

    handle = kernel.OpenFileMappingW(_FILE_MAP_READ, 0, _SHARED_MEMORY_NAME.format(pid))
    if not handle:
        raise OSError(ctypes.get_last_error(), "Surpac shared-memory mapping was not found")
    view = None
    try:
        view = kernel.MapViewOfFile(handle, _FILE_MAP_READ, 0, 0, 0)
        if not view:
            raise OSError(ctypes.get_last_error(), "Unable to map Surpac shared memory")
        header = ctypes.string_at(view, 4)
        size = struct.unpack("<I", header)[0]
        if size != _SHARED_MEMORY_SIZE:
            raise SharedMemoryFormatError(f"Unsupported Surpac shared-memory size: {size}")
        return parse_shared_memory(ctypes.string_at(view, size))
    finally:
        if view:
            kernel.UnmapViewOfFile(view)
        kernel.CloseHandle(handle)


class _TcpRowOwnerPid(ctypes.Structure):
    _fields_ = (
        ("state", ctypes.c_ulong),
        ("local_address", ctypes.c_ulong),
        ("local_port", ctypes.c_ulong),
        ("remote_address", ctypes.c_ulong),
        ("remote_port", ctypes.c_ulong),
        ("owning_pid", ctypes.c_ulong),
    )


def _listener_bindings(port: int) -> set[tuple[str, int]]:
    """Return the IPv4 listening addresses and owning PIDs for this port."""
    if os.name != "nt":
        raise OSError("Surpac listener ownership checks are available only on Windows")
    iphlpapi = ctypes.WinDLL("iphlpapi", use_last_error=True)
    iphlpapi.GetExtendedTcpTable.argtypes = (
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_ulong),
        ctypes.c_int,
        ctypes.c_ulong,
        ctypes.c_int,
        ctypes.c_ulong,
    )
    iphlpapi.GetExtendedTcpTable.restype = ctypes.c_ulong

    required_size = ctypes.c_ulong(0)
    result = iphlpapi.GetExtendedTcpTable(
        None,
        ctypes.byref(required_size),
        0,
        socket.AF_INET,
        _TCP_TABLE_OWNER_PID_ALL,
        0,
    )
    if result not in (0, _ERROR_INSUFFICIENT_BUFFER):
        raise OSError(result, "GetExtendedTcpTable size query failed")
    if required_size.value == 0:
        return set()

    buffer = ctypes.create_string_buffer(required_size.value)
    result = iphlpapi.GetExtendedTcpTable(
        buffer,
        ctypes.byref(required_size),
        0,
        socket.AF_INET,
        _TCP_TABLE_OWNER_PID_ALL,
        0,
    )
    if result != 0:
        raise OSError(result, "GetExtendedTcpTable read failed")

    count = ctypes.c_ulong.from_buffer(buffer).value
    row_size = ctypes.sizeof(_TcpRowOwnerPid)
    first_row = ctypes.addressof(buffer) + ctypes.sizeof(ctypes.c_ulong)
    bindings: set[tuple[str, int]] = set()
    for index in range(count):
        address = first_row + index * row_size
        row = _TcpRowOwnerPid.from_buffer_copy(ctypes.string_at(address, row_size))
        local_port = socket.ntohs(int(row.local_port) & 0xFFFF)
        if row.state == _TCP_STATE_LISTEN and local_port == port:
            local_address = socket.inet_ntoa(struct.pack('<I', row.local_address))
            bindings.add((local_address, int(row.owning_pid)))
    return bindings


def _listener_owner_pids(port: int) -> set[int]:
    """Return the same owners reachable through the IPv4 loopback check."""
    return {pid for address, pid in _listener_bindings(port) if address in (_LOOPBACK, '0.0.0.0')}


def inspect_listener_security(port: int, expected_pid: int) -> dict:
    bindings = sorted(_listener_bindings(port))
    owners = {pid for address, pid in bindings if address in (_LOOPBACK, '0.0.0.0')}
    if any(address == '0.0.0.0' for address, _ in bindings):
        status = 'WILDCARD_BIND_WARNING'
    elif owners != {expected_pid}:
        status = 'LISTENER_OWNER_UNVERIFIED'
    elif any(address != _LOOPBACK and pid == expected_pid for address, pid in bindings):
        status = 'NON_LOOPBACK_BIND_WARNING'
    else:
        status = 'LOOPBACK_ONLY'
    return dict(status=status, port=port, expected_pid=expected_pid, owner_matches=owners == {expected_pid},
                bindings=[dict(address=address, pid=pid) for address, pid in bindings])


def discover_sessions(executable: str | Path = SURPAC_EXE) -> list[SessionIdentity]:
    """Find running Surpac sessions matching a known executable and owned port."""
    try:
        executable_path = Path(executable).resolve(strict=True)
        executable_key = _canonical_path(executable_path)
        fingerprint = _sha256_file(executable_path)
    except OSError:
        return []

    sessions: list[SessionIdentity] = []
    for candidate_pid in _enumerate_process_ids(executable_path.name):
        try:
            process = _process_identity(candidate_pid)
            if process is None:
                continue
            pid, start_time, process_executable = process
            if pid != candidate_pid or _canonical_path(process_executable) != executable_key:
                continue
            shared = _read_shared_memory(pid)
            owners = _listener_owner_pids(shared.port)
            if owners != {pid}:
                continue
            sessions.append(
                SessionIdentity(
                    session_id=_session_id(pid, start_time, fingerprint, shared.version, shared.port),
                    pid=pid,
                    start_time=start_time,
                    executable=str(executable_path),
                    version=shared.version,
                    port=shared.port,
                )
            )
        except (OSError, SharedMemoryFormatError, ValueError):
            continue
    return sorted(sessions, key=lambda identity: (identity.pid, identity.start_time))


def _validate_identity(identity: SessionIdentity) -> None:
    process = _process_identity(identity.pid)
    if process is None:
        raise SessionIdentityError("Surpac process is no longer accessible")
    pid, start_time, executable = process
    if pid != identity.pid or start_time != identity.start_time:
        raise SessionIdentityError("Surpac PID was reused or its start time changed")
    if not _same_path(executable, identity.executable):
        raise SessionIdentityError("Surpac executable path changed")
    try:
        fingerprint = _sha256_file(executable)
    except OSError as error:
        raise SessionIdentityError("Surpac executable fingerprint is unavailable") from error

    try:
        shared = _read_shared_memory(pid)
    except (OSError, SharedMemoryFormatError) as error:
        raise SessionIdentityError("Surpac shared-memory identity changed") from error
    if shared.product != "Surpac" or shared.port != identity.port or shared.version != identity.version:
        raise SessionIdentityError("Surpac shared-memory port or version changed")
    if _listener_owner_pids(shared.port) != {pid}:
        raise SessionIdentityError("Surpac RCTL port is no longer owned only by this process")

    current_id = _session_id(pid, start_time, fingerprint, shared.version, shared.port)
    if current_id != identity.session_id:
        raise SessionIdentityError("Surpac executable fingerprint no longer matches the session")


class NativeSessionClient:
    """A single-request-at-a-time RCTL client bound to one session identity."""

    def __init__(
        self,
        identity: SessionIdentity,
        timeout: float = 10.0,
        max_response_bytes: int = 1_048_576,
    ):
        if not isinstance(identity, SessionIdentity):
            raise TypeError("identity must be a SessionIdentity")
        if not 1 <= identity.port <= 65535:
            raise ValueError("session port is outside the TCP port range")
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        if max_response_bytes < 1:
            raise ValueError("max_response_bytes must be positive")
        self.identity = identity
        self.timeout = float(timeout)
        self.max_response_bytes = int(max_response_bytes)

    def request(self, script: str) -> str:
        """Send one trusted-internal Tcl dispatcher request and read to EOF.

        Each exchange uses a fresh loopback connection. Timeouts and transport
        errors are returned to the caller without an automatic retry because
        the native side may already have executed the command.
        """
        return self.request_with_dispatch(script, None)

    def request_with_dispatch(self, script: str, before_send) -> str:
        """Let a caller persist dispatch intent immediately before the first send."""
        payload = encode_request(script)
        _validate_identity(self.identity)
        deadline = time.monotonic() + self.timeout

        def remaining() -> float:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError("RCTL request timed out; native outcome requires reconciliation")
            return left

        chunks: list[bytes] = []
        total = 0
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as channel:
            channel.settimeout(remaining())
            channel.connect((_LOOPBACK, self.identity.port))
            # A second owner read closes the common race between discovery and
            # connection; a mismatched listener is never sent a script.
            if _listener_owner_pids(self.identity.port) != {self.identity.pid}:
                raise SessionIdentityError("Surpac RCTL port owner changed before request send")
            channel.settimeout(remaining())
            if before_send is not None:
                before_send()
            channel.sendall(payload)
            while True:
                channel.settimeout(remaining())
                chunk = channel.recv(min(65536, self.max_response_bytes - total + 1))
                if not chunk:
                    break
                total += len(chunk)
                if total > self.max_response_bytes:
                    raise ResponseTooLargeError(
                        f"RCTL response exceeded {self.max_response_bytes} bytes"
                    )
                chunks.append(chunk)

        response = b"".join(chunks)
        if not response.startswith(_RESULT_PREFIX) or not response.endswith(_RESULT_SUFFIX):
            raise SessionProtocolError("RCTL response is unframed or truncated; reconcile the native receipt")
        # Only the diagnostic body uses the native process encoding. Business
        # values come from the independent UTF-8 receipt files.
        body = response[len(_RESULT_PREFIX):-len(_RESULT_SUFFIX)]
        for encoding in dict.fromkeys(('utf-8', locale.getpreferredencoding(False), 'cp936')):
            try:
                diagnostic = body.decode(encoding)
                break
            except (UnicodeDecodeError, LookupError):
                continue
        else:
            diagnostic = body.decode('utf-8', errors='backslashreplace')
        return _RESULT_PREFIX.decode('ascii') + diagnostic + _RESULT_SUFFIX.decode('ascii')
