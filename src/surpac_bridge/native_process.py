"""Start owned native jobs without opening windows on the user's desktop.

This is a local Win32 desktop, not a security sandbox or a virtual machine.
Only a verified isolated GUI worker uses its interactive desktop. No desktop
switch, mouse event or foreground operation is performed by this module.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes as w
import os
from pathlib import Path
import subprocess
import uuid


class NativeProcess:
    def __init__(self, kernel, user, handle, desktop, pid, name):
        self._kernel, self._user = kernel, user
        self._handle, self._desktop = handle, desktop
        self.pid, self.desktop_name, self.returncode = pid, name, None

    def poll(self):
        if self.returncode is None:
            state = self._kernel.WaitForSingleObject(self._handle, 0)
            if state == 0:
                code = w.DWORD()
                if not self._kernel.GetExitCodeProcess(self._handle, ctypes.byref(code)):
                    raise ctypes.WinError(ctypes.get_last_error())
                self.returncode = code.value
            elif state != 258:
                raise ctypes.WinError(ctypes.get_last_error())
        return self.returncode

    def wait(self, timeout=None):
        duration = 0xFFFFFFFF if timeout is None else min(int(max(0, timeout) * 1000), 0xFFFFFFFE)
        state = self._kernel.WaitForSingleObject(self._handle, duration)
        if state == 258:
            raise subprocess.TimeoutExpired('owned Surpac native process', timeout)
        if state != 0:
            raise ctypes.WinError(ctypes.get_last_error())
        return self.poll()

    def close(self):
        # Closing our handles never terminates an unsaved application.
        if self._handle:
            self._kernel.CloseHandle(self._handle)
            self._handle = None
        if self._desktop:
            self._user.CloseDesktop(self._desktop)
            self._desktop = None

    def __del__(self):
        self.close()


def launch_surpac(arguments, *, root, cwd, stdout, stderr, env=None):
    """Launch a prevalidated argv, inheriting only stdio and its own desktop."""
    if os.name != 'nt':
        raise OSError('Native Surpac execution requires Windows')
    if Path(arguments[0]).name.lower() != 'surpac2.exe':
        raise ValueError('This launcher is only for the configured Surpac executable')
    # MCP stdio hosts intentionally inherit a small environment. WPF's NET4
    # font subsystem still requires windir, which that subset may omit.
    # Query the OS, and repair only this child block; never change os.environ
    # or user/machine settings and never assume Windows lives on C:.
    env = windows_child_environment(env, windows_directory())
    if (Path(root) / 'execution.local.json').is_file():
        from .execution_environment import require_isolated_gui
        require_isolated_gui(Path(root))
        return subprocess.Popen(arguments, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                stdout=stdout, stderr=stderr, shell=False)
    return _private_desktop_process(arguments, cwd=cwd, stdout=stdout, stderr=stderr, env=env)


def windows_directory():
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetWindowsDirectoryW.argtypes = [w.LPWSTR, w.UINT]
    kernel.GetWindowsDirectoryW.restype = w.UINT
    size = 32768
    buffer = ctypes.create_unicode_buffer(size)
    count = kernel.GetWindowsDirectoryW(buffer, size)
    if not count or count >= size:
        raise ctypes.WinError(ctypes.get_last_error())
    return buffer.value


def windows_child_environment(env, directory):
    """Return a fresh case-insensitive Windows child block with OS font paths."""
    from pathlib import PureWindowsPath
    path = PureWindowsPath(directory)
    if not path.is_absolute() or '\0' in directory or not path.drive:
        raise ValueError('The OS must supply an absolute Windows directory')
    original = os.environ if env is None else env
    result = {key: value for key, value in original.items()
              if key.casefold() not in {'windir', 'systemroot'}}
    result.update(windir=str(path), SystemRoot=str(path))
    return result


def _private_desktop_process(arguments, *, cwd, stdout, stderr, env):
    import msvcrt

    class Startup(ctypes.Structure):
        _fields_ = [('cb', w.DWORD), ('lpReserved', w.LPWSTR), ('lpDesktop', w.LPWSTR),
            ('lpTitle', w.LPWSTR), ('dwX', w.DWORD), ('dwY', w.DWORD), ('dwXSize', w.DWORD),
            ('dwYSize', w.DWORD), ('dwXCountChars', w.DWORD), ('dwYCountChars', w.DWORD),
            ('dwFillAttribute', w.DWORD), ('dwFlags', w.DWORD), ('wShowWindow', w.WORD),
            ('cbReserved2', w.WORD), ('lpReserved2', ctypes.POINTER(w.BYTE)),
            ('hStdInput', w.HANDLE), ('hStdOutput', w.HANDLE), ('hStdError', w.HANDLE)]

    class StartupEx(ctypes.Structure):
        _fields_ = [('StartupInfo', Startup), ('lpAttributeList', ctypes.c_void_p)]

    class ProcessInfo(ctypes.Structure):
        _fields_ = [('hProcess', w.HANDLE), ('hThread', w.HANDLE), ('dwProcessId', w.DWORD), ('dwThreadId', w.DWORD)]

    class SecurityAttributes(ctypes.Structure):
        _fields_ = [('nLength', w.DWORD), ('lpSecurityDescriptor', ctypes.c_void_p), ('bInheritHandle', w.BOOL)]

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    user = ctypes.WinDLL('user32', use_last_error=True)
    for dll, name, args, restype in [
        (user, 'CreateDesktopW', [w.LPCWSTR, w.LPCWSTR, ctypes.c_void_p, w.DWORD, w.DWORD, ctypes.c_void_p], w.HANDLE),
        (user, 'CloseDesktop', [w.HANDLE], w.BOOL),
        (kernel, 'InitializeProcThreadAttributeList', [ctypes.c_void_p, w.DWORD, w.DWORD, ctypes.POINTER(ctypes.c_size_t)], w.BOOL),
        (kernel, 'UpdateProcThreadAttribute', [ctypes.c_void_p, w.DWORD, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p], w.BOOL),
        (kernel, 'DeleteProcThreadAttributeList', [ctypes.c_void_p], None),
        (kernel, 'CreateProcessW', [w.LPCWSTR, w.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, w.BOOL, w.DWORD, ctypes.c_void_p, w.LPCWSTR, ctypes.POINTER(StartupEx), ctypes.POINTER(ProcessInfo)], w.BOOL),
        (kernel, 'CloseHandle', [w.HANDLE], w.BOOL),
        (kernel, 'WaitForSingleObject', [w.HANDLE, w.DWORD], w.DWORD),
        (kernel, 'GetExitCodeProcess', [w.HANDLE, ctypes.POINTER(w.DWORD)], w.BOOL),
    ]:
        fn = getattr(dll, name)
        fn.argtypes, fn.restype = args, restype

    name = 'SurpacNative_' + uuid.uuid4().hex
    # No DESKTOP_SWITCHDESKTOP right is requested.
    security = SecurityAttributes(ctypes.sizeof(SecurityAttributes), None, True)
    desktop = user.CreateDesktopW(name, None, None, 0, 0xC7, ctypes.byref(security))
    if not desktop:
        raise ctypes.WinError(ctypes.get_last_error())
    descriptors, initialized, transferred = [], False, False
    try:
        with open(os.devnull, 'rb') as null_input:
            for stream in (null_input, stdout, stderr):
                fd = os.dup(stream.fileno())
                descriptors.append(fd)
                os.set_inheritable(fd, True)
        std_handles = [msvcrt.get_osfhandle(fd) for fd in descriptors]
        # Keep the desktop alive even if a one-shot caller exits before USER32
        # initializes the child. Its inherited desktop handle closes on exit.
        handles = (w.HANDLE * 4)(*std_handles, desktop)
        size = ctypes.c_size_t()
        kernel.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
        attributes = ctypes.create_string_buffer(size.value)
        if not kernel.InitializeProcThreadAttributeList(attributes, 1, 0, ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        initialized = True
        # Explicit HANDLE_LIST avoids inheriting MCP pipes or unrelated handles.
        if not kernel.UpdateProcThreadAttribute(attributes, 0, 0x20002,
                ctypes.cast(handles, ctypes.c_void_p), ctypes.sizeof(handles), None, None):
            raise ctypes.WinError(ctypes.get_last_error())
        startup = StartupEx()
        startup.StartupInfo.cb = ctypes.sizeof(startup)
        startup.StartupInfo.lpDesktop = 'WinSta0\\' + name
        startup.StartupInfo.dwFlags = 0x1 | 0x80 | 0x100
        startup.StartupInfo.wShowWindow = 0
        startup.StartupInfo.hStdInput, startup.StartupInfo.hStdOutput, startup.StartupInfo.hStdError = std_handles
        startup.lpAttributeList = ctypes.cast(attributes, ctypes.c_void_p)
        environment = os.environ.copy() if env is None else env
        block = ctypes.create_unicode_buffer('\0'.join(f'{k}={v}' for k, v in
            sorted(environment.items(), key=lambda pair: pair[0].upper())) + '\0\0')
        command = ctypes.create_unicode_buffer(subprocess.list2cmdline([str(arg) for arg in arguments]))
        info = ProcessInfo()
        if not kernel.CreateProcessW(str(arguments[0]), command, None, None, True,
                0x400 | 0x80000, block, str(cwd), ctypes.byref(startup), ctypes.byref(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        kernel.CloseHandle(info.hThread)
        process = NativeProcess(kernel, user, info.hProcess, desktop, info.dwProcessId, name)
        transferred = True
        return process
    finally:
        if initialized:
            kernel.DeleteProcThreadAttributeList(attributes)
        for fd in descriptors:
            os.close(fd)
        if not transferred:
            user.CloseDesktop(desktop)
