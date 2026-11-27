"""Real project-owned native Win32 modal dialog observation and semantic response.

Coordinates with existing GUI/Java channels without mouse, keyboard, or focus hijacking.
Only operates on standard #32770 dialogs of the verified owned Surpac process
and its exact vendor ServiceController child on the same private desktop.
"""
from __future__ import annotations

import ctypes as C
from ctypes import wintypes as W
import hashlib
import json
import os
import re
import time
from pathlib import Path
from typing import Any

from .java_controls import owned_binding, JabClient
from .session import _process_identity


WC_DIALOG = "#32770"


def _process_relations():
    """Read PID/parent pairs only; no command lines, memory reads or injection."""
    class Entry(C.Structure):
        _fields_ = [("dwSize", W.DWORD), ("cntUsage", W.DWORD),
            ("th32ProcessID", W.DWORD), ("th32DefaultHeapID", C.c_size_t),
            ("th32ModuleID", W.DWORD), ("cntThreads", W.DWORD),
            ("th32ParentProcessID", W.DWORD), ("pcPriClassBase", W.LONG),
            ("dwFlags", W.DWORD), ("szExeFile", W.WCHAR * 260)]
    kernel = C.WinDLL("kernel32", use_last_error=True)
    kernel.CreateToolhelp32Snapshot.argtypes, kernel.CreateToolhelp32Snapshot.restype = [W.DWORD, W.DWORD], W.HANDLE
    kernel.Process32FirstW.argtypes, kernel.Process32FirstW.restype = [W.HANDLE, C.POINTER(Entry)], W.BOOL
    kernel.Process32NextW.argtypes, kernel.Process32NextW.restype = [W.HANDLE, C.POINTER(Entry)], W.BOOL
    kernel.CloseHandle.argtypes = [W.HANDLE]
    handle = kernel.CreateToolhelp32Snapshot(2, 0)
    if handle == C.c_void_p(-1).value:
        raise C.WinError(C.get_last_error())
    try:
        entry, result = Entry(), []
        entry.dwSize = C.sizeof(entry)
        if not kernel.Process32FirstW(handle, C.byref(entry)):
            raise C.WinError(C.get_last_error())
        while True:
            result.append((int(entry.th32ProcessID), int(entry.th32ParentProcessID)))
            if not kernel.Process32NextW(handle, C.byref(entry)):
                if C.get_last_error() != 18:  # ERROR_NO_MORE_FILES
                    raise C.WinError(C.get_last_error())
                return result
    finally:
        kernel.CloseHandle(handle)


def trusted_module_children(identity, *, records=None, probe=None):
    """Only the vendor's exact direct child joins this owned dialog scope.

    The window must separately be on the verified private desktop. A parent PID
    alone is insufficient: verify image path and creation time against the live
    root generation. No arbitrary descendants or caller-selected process IDs.
    """
    expected = Path(identity["executable"]).parent / "ServiceController" / "ServiceController.exe"
    expected = os.path.normcase(os.path.realpath(expected))
    result = {}
    for pid, parent in _process_relations() if records is None else records:
        if parent != identity["pid"]:
            continue
        actual = (probe or _process_identity)(pid)
        if (actual and actual[0] == pid and int(actual[1]) >= int(identity["start_time"])
                and os.path.normcase(os.path.realpath(actual[2])) == expected):
            result[pid] = actual
    return result

# Win32 Window Styles & Metrics
GWL_STYLE = -16
GWL_EXSTYLE = -20
WS_VISIBLE = 0x10000000
WS_DISABLED = 0x08000000
WS_CHILD = 0x40000000

# Edit Styles & Messages
ES_PASSWORD = 0x0020
EM_GETPASSWORDCHAR = 0x00D2
WM_GETTEXT = 0x000D
WM_GETTEXTLENGTH = 0x000E

# Button Styles & Messages
BM_CLICK = 0x00F5
WM_COMMAND = 0x0111
BN_CLICKED = 0

BS_TYPEMASK = 0x0000000F
BS_PUSHBUTTON = 0x00000000
BS_DEFPUSHBUTTON = 0x00000001
BS_CHECKBOX = 0x00000002
BS_AUTOCHECKBOX = 0x00000003
BS_RADIOBUTTON = 0x00000004
BS_3STATE = 0x00000005
BS_AUTO3STATE = 0x00000006
BS_GROUPBOX = 0x00000007
BS_AUTORADIOBUTTON = 0x00000009

# SendMessageTimeout flags
SMTO_NORMAL = 0x0000
SMTO_BLOCK = 0x0001
SMTO_ABORTIFHUNG = 0x0002
SMTO_NOTIMEOUTIFNOTHUNG = 0x0008

STANDARD_BUTTON_IDS: dict[int, str] = {
    1: "IDOK",
    2: "IDCANCEL",
    3: "IDABORT",
    4: "IDRETRY",
    5: "IDIGNORE",
    6: "IDYES",
    7: "IDNO",
    8: "IDCLOSE",
    9: "IDHELP",
}


def button_type_info(style: int) -> tuple[str, bool]:
    """Extract semantic button classification and default push button state from style."""
    btype = style & BS_TYPEMASK
    mapping = {
        BS_PUSHBUTTON: "push_button",
        BS_DEFPUSHBUTTON: "def_push_button",
        BS_CHECKBOX: "check_box",
        BS_AUTOCHECKBOX: "auto_check_box",
        BS_RADIOBUTTON: "radio_button",
        BS_3STATE: "3state",
        BS_AUTO3STATE: "auto_3state",
        BS_GROUPBOX: "group_box",
        BS_AUTORADIOBUTTON: "auto_radio_button",
    }
    name = mapping.get(btype, "button")
    is_default = (btype == BS_DEFPUSHBUTTON)
    return name, is_default


def dialog_digest(dialog_info: dict, controls: list[dict]) -> str:
    """Compute a deterministic hash of the dialog layout and control structure."""
    basis = [
        dialog_info.get("hwnd"),
        dialog_info.get("pid"),
        dialog_info.get("process_start_time"),
        dialog_info.get("title", ""),
        dialog_info.get("class_name", ""),
        [
            [
                c.get("control_id"),
                c.get("class_name"),
                c.get("text"),
                c.get("enabled"),
                c.get("visible"),
                c.get("style"),
            ]
            for c in sorted(controls, key=lambda x: (x.get("control_id", 0), x.get("hwnd", 0)))
        ],
    ]
    encoded = json.dumps(basis, sort_keys=True, ensure_ascii=False).encode("utf8")
    return hashlib.sha256(encoded).hexdigest()


class DialogBackend:
    """Testable backend abstraction isolating Win32 native calls."""

    def __init__(self, pid: int | None = None):
        self.pid = pid

    def get_desktop_windows(self) -> list[dict]:
        raise NotImplementedError

    def owns_pid(self, pid) -> bool:
        return self.pid is None or pid is None or pid == self.pid

    def get_main_window(self) -> dict | None:
        windows = self.get_desktop_windows()
        if self.pid is not None:
            windows = [w for w in windows if w.get("pid") is None or w.get("pid") == self.pid]
        for w in windows:
            if w.get("class_name") in {"SunAwtFrame", "SunAwtWindow"}:
                return w
        for w in windows:
            if w.get("class_name") != WC_DIALOG:
                return w
        return None

    def is_main_window_disabled(self) -> tuple[bool, int | None]:
        main = self.get_main_window()
        if main is None:
            return False, None
        return not bool(main.get("enabled", True)), main.get("hwnd")

    def get_child_controls(self, dialog_hwnd: int, limit: int = 50) -> list[dict]:
        raise NotImplementedError

    def send_button_action(
        self,
        dialog_hwnd: int,
        button_hwnd: int,
        control_id: int,
        method: str = "BM_CLICK",
        timeout_ms: int = 3000,
    ) -> dict:
        raise NotImplementedError

    def verify_window_alive(self, hwnd: int) -> bool:
        windows = self.get_desktop_windows()
        return any(w["hwnd"] == hwnd and w.get("visible", False) for w in windows)

    def verify_control_alive(self, dialog_hwnd: int, button_hwnd: int, control_id: int) -> dict | None:
        controls = self.get_child_controls(dialog_hwnd, limit=200)
        for c in controls:
            if c["hwnd"] == button_hwnd and c["control_id"] == control_id:
                return c
        return None


class Win32DialogBackend(DialogBackend):
    """Production Win32 backend bound to the verified private Surpac desktop."""

    def __init__(self, identity: dict, launch: dict):
        super().__init__(pid=identity["pid"])
        self.identity = identity
        self.launch = launch
        self.start_time = identity["start_time"]
        self.desktop_name = launch["execution_desktop"]
        self.module_identities = trusted_module_children(identity)

        # Reuse JabClient without Java accessibility to verify private desktop isolation and setup USER32
        self.client = JabClient(identity, launch, load_accessibility=False)
        self.u = self.client.u

        # Define additional Win32 functions required for native dialogs
        self._child_callback_type = C.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
        self.u.EnumChildWindows.argtypes = [W.HWND, self._child_callback_type, W.LPARAM]
        self.u.GetDlgCtrlID.argtypes = [W.HWND]
        self.u.GetDlgCtrlID.restype = C.c_int
        self.u.GetParent.argtypes = [W.HWND]
        self.u.GetParent.restype = W.HWND
        self.u.IsChild.argtypes = [W.HWND, W.HWND]
        self.u.IsChild.restype = W.BOOL
        self.u.IsWindow.argtypes = [W.HWND]
        self.u.IsWindow.restype = W.BOOL

        # 64-bit GetWindowLongPtrW vs GetWindowLongW
        if hasattr(self.u, "GetWindowLongPtrW"):
            self.u.GetWindowLongPtrW.argtypes = [W.HWND, C.c_int]
            self.u.GetWindowLongPtrW.restype = C.c_ssize_t
            self._get_window_long = self.u.GetWindowLongPtrW
        else:
            self.u.GetWindowLongW.argtypes = [W.HWND, C.c_int]
            self.u.GetWindowLongW.restype = C.c_long
            self._get_window_long = self.u.GetWindowLongW

        self.u.SendMessageTimeoutW.argtypes = [
            W.HWND,
            W.UINT,
            W.WPARAM,
            W.LPARAM,
            W.UINT,
            W.UINT,
            C.POINTER(C.c_size_t),
        ]
        self.u.SendMessageTimeoutW.restype = C.c_ssize_t

    def get_desktop_windows(self) -> list[dict]:
        found: list[dict] = []

        @self.client.callback_type
        def collect(hwnd, unused):
            pid = W.DWORD()
            self.u.GetWindowThreadProcessId(hwnd, C.byref(pid))
            if not self.owns_pid(pid.value) or not self.u.IsWindowVisible(hwnd):
                return True
            cls, title = C.create_unicode_buffer(128), C.create_unicode_buffer(1024)
            self.u.GetClassNameW(hwnd, cls, len(cls))
            self.u.GetWindowTextW(hwnd, title, len(title))
            style = self._get_window_long(hwnd, GWL_STYLE)
            ex_style = self._get_window_long(hwnd, GWL_EXSTYLE)
            enabled = bool(self.u.IsWindowEnabled(hwnd)) and not bool(style & WS_DISABLED)
            rect = W.RECT()
            self.u.GetWindowRect(hwnd, C.byref(rect))
            found.append({
                "hwnd": int(hwnd),
                "pid": int(pid.value),
                "process_start_time": str(self.start_time if pid.value == self.pid else self.module_identities[pid.value][1]),
                "process_scope": "OWNED_SURPAC" if pid.value == self.pid else "VERIFIED_VENDOR_DIRECT_CHILD",
                "title": title.value,
                "class_name": cls.value,
                "style": int(style),
                "ex_style": int(ex_style),
                "enabled": enabled,
                "visible": True,
                "rect": [rect.left, rect.top, rect.right, rect.bottom],
            })
            return True

        if not self.u.EnumDesktopWindows(self.client.desktop, collect, 0):
            raise C.WinError(C.get_last_error())
        return found

    def owns_pid(self, pid) -> bool:
        return pid == self.pid or pid in self.module_identities

    def get_child_controls(self, dialog_hwnd: int, limit: int = 50) -> list[dict]:
        controls: list[dict] = []
        dialog_pid = W.DWORD()
        self.u.GetWindowThreadProcessId(dialog_hwnd, C.byref(dialog_pid))
        if not self.owns_pid(dialog_pid.value):
            raise ValueError("Dialog no longer belongs to the exact owned process or verified vendor child")

        @self._child_callback_type
        def collect_child(hwnd, unused):
            if len(controls) >= limit:
                return False
            pid = W.DWORD()
            self.u.GetWindowThreadProcessId(hwnd, C.byref(pid))
            if pid.value != dialog_pid.value:
                return True
            if not self.u.IsChild(dialog_hwnd, hwnd) and self.u.GetParent(hwnd) != dialog_hwnd:
                return True

            cls = C.create_unicode_buffer(128)
            self.u.GetClassNameW(hwnd, cls, len(cls))
            class_name = cls.value
            control_id = int(self.u.GetDlgCtrlID(hwnd))
            style = int(self._get_window_long(hwnd, GWL_STYLE))
            ex_style = int(self._get_window_long(hwnd, GWL_EXSTYLE))
            visible = bool(self.u.IsWindowVisible(hwnd))
            enabled = bool(self.u.IsWindowEnabled(hwnd)) and not bool(style & WS_DISABLED)
            rect = W.RECT()
            self.u.GetWindowRect(hwnd, C.byref(rect))

            # Check for password field
            is_password = False
            class_lower = class_name.lower()
            if "edit" in class_lower:
                if bool(style & ES_PASSWORD):
                    is_password = True
                else:
                    pwd_char = C.c_size_t()
                    password_known = self.u.SendMessageTimeoutW(
                        hwnd, EM_GETPASSWORDCHAR, 0, 0,
                        SMTO_ABORTIFHUNG | SMTO_BLOCK, 500, C.byref(pwd_char)
                    )
                    is_password = not password_known or pwd_char.value != 0

            # Read text non-blockingly, excluding password fields
            text: str | None = None
            if not is_password:
                buf = C.create_unicode_buffer(1024)
                res = C.c_size_t()
                ok = self.u.SendMessageTimeoutW(
                    hwnd, WM_GETTEXT, len(buf), C.cast(buf, C.c_void_p).value,
                    SMTO_ABORTIFHUNG | SMTO_BLOCK, 1000, C.byref(res)
                )
                if ok:
                    text = buf.value

            # Control classification
            ctl_type = "other"
            b_type = None
            is_default = False
            if class_lower == "button":
                ctl_type = "button"
                b_type, is_default = button_type_info(style)
            elif class_lower == "static":
                ctl_type = "static"
            elif "edit" in class_lower:
                ctl_type = "edit"
            elif "combobox" in class_lower:
                ctl_type = "combobox"
            elif "listbox" in class_lower:
                ctl_type = "listbox"

            standard_name = STANDARD_BUTTON_IDS.get(control_id)

            controls.append({
                "hwnd": int(hwnd),
                "control_id": control_id,
                "standard_id_name": standard_name,
                "class_name": class_name,
                "type": ctl_type,
                "button_type": b_type,
                "is_default": is_default,
                "text": text,
                "is_password": is_password,
                "enabled": enabled,
                "visible": visible,
                "style": style,
                "ex_style": ex_style,
                "rect": [rect.left, rect.top, rect.right, rect.bottom],
            })
            return True

        self.u.EnumChildWindows(dialog_hwnd, collect_child, 0)
        return controls

    def send_button_action(
        self,
        dialog_hwnd: int,
        button_hwnd: int,
        control_id: int,
        method: str = "BM_CLICK",
        timeout_ms: int = 3000,
    ) -> dict:
        actual = _process_identity(self.pid)
        if (not actual or actual[0] != self.pid
                or int(actual[1]) != int(self.identity["start_time"])
                or os.path.normcase(os.path.realpath(actual[2])) !=
                   os.path.normcase(os.path.realpath(self.identity["executable"]))):
            raise ValueError("Owned Surpac generation changed before dialog input")
        dialog_pid, button_pid = W.DWORD(), W.DWORD()
        self.u.GetWindowThreadProcessId(dialog_hwnd, C.byref(dialog_pid))
        self.u.GetWindowThreadProcessId(button_hwnd, C.byref(button_pid))
        if (not self.owns_pid(dialog_pid.value) or button_pid.value != dialog_pid.value
                or not self.u.IsChild(dialog_hwnd, button_hwnd)):
            raise ValueError("Dialog/button ownership changed before input")
        if dialog_pid.value != self.pid and _process_identity(dialog_pid.value) != self.module_identities.get(dialog_pid.value):
            raise ValueError("Vendor module generation changed before dialog input")
        res = C.c_size_t()
        if method == "BM_CLICK":
            ok = self.u.SendMessageTimeoutW(
                button_hwnd, BM_CLICK, 0, 0,
                SMTO_ABORTIFHUNG | SMTO_BLOCK, timeout_ms, C.byref(res)
            )
        elif method == "WM_COMMAND":
            wparam = (BN_CLICKED << 16) | (control_id & 0xFFFF)
            ok = self.u.SendMessageTimeoutW(
                dialog_hwnd, WM_COMMAND, wparam, button_hwnd,
                SMTO_ABORTIFHUNG | SMTO_BLOCK, timeout_ms, C.byref(res)
            )
        else:
            raise ValueError(f"Unsupported action method: {method}; only BM_CLICK or WM_COMMAND are allowed")

        if not ok:
            err = C.get_last_error()
            if err == 0:
                # SendMessageTimeout failed due to timeout
                raise TimeoutError(f"SendMessageTimeoutW timed out after {timeout_ms}ms")
            raise C.WinError(err)

        return {
            "ok": True,
            "method": method,
            "control_id": control_id,
            "button_hwnd": button_hwnd,
            "dialog_hwnd": dialog_hwnd,
            "result_code": res.value,
        }


def execute(root: Path, request: dict, backend: DialogBackend | None = None) -> dict:
    """Execute a native dialog request on the exact owned private desktop."""
    action = request.get("action")
    session_id = request.get("session_id")
    if not session_id or not isinstance(session_id, str):
        raise ValueError("Specify an exact session_id")
    if action not in ("windows", "observe", "act", "capture"):
        raise ValueError("Use an owned native dialog action")

    if backend is None:
        binding, launch = owned_binding(root, session_id)
        backend = Win32DialogBackend(binding["identity"], launch)

    windows = backend.get_desktop_windows()
    windows = [w for w in windows if backend.owns_pid(w.get("pid"))]
    dialogs = [w for w in windows if w["class_name"] == WC_DIALOG]
    if action == "windows":
        return {"windows": dialogs}
    if action == "capture":
        import base64
        from .window_capture import capture_window_png

        targets = [dialog for dialog in dialogs if dialog["hwnd"] == request.get("dialog_id")]
        if len(targets) != 1:
            raise ValueError("Select a current owned dialog HWND")
        window = targets[0]
        pixels = capture_window_png(backend, window["hwnd"])
        if window not in backend.get_desktop_windows():
            raise ValueError("Owned dialog changed during capture")
        return dict(window=window, png_base64=base64.b64encode(pixels).decode("ascii"))
    main_disabled, main_hwnd = backend.is_main_window_disabled()

    if action == "observe":
        limit = int(request.get("limit", 50))
        limit = max(1, min(limit, 200))
        target_hwnd = request.get("dialog_id") or request.get("hwnd")

        selected_dialog = None
        if target_hwnd is not None:
            matched = [d for d in dialogs if d["hwnd"] == target_hwnd]
            if not matched:
                raise ValueError(f"Dialog HWND {target_hwnd} not found among visible #32770 windows of owned process")
            selected_dialog = matched[0]
        elif len(dialogs) == 1:
            selected_dialog = dialogs[0]
        elif len(dialogs) > 1:
            # Return metadata of all dialogs so agent can specify
            return {
                "ok": True,
                "action": "observe",
                "dialogs_count": len(dialogs),
                "dialogs": dialogs,
                "dialog": None,
                "controls": [],
                "buttons": [],
                "layout_digest": None,
                "main_window_disabled": main_disabled,
                "main_window_hwnd": main_hwnd,
                "multiple_dialogs": True,
                "next_action": "Multiple dialogs detected; re-observe specifying the exact dialog_id from the dialogs list",
            }

        if selected_dialog is None:
            return {
                "ok": True,
                "action": "observe",
                "dialogs_count": 0,
                "dialogs": [],
                "dialog": None,
                "controls": [],
                "buttons": [],
                "layout_digest": None,
                "main_window_disabled": main_disabled,
                "main_window_hwnd": main_hwnd,
                "next_action": "No visible #32770 dialogs currently present for this owned Surpac process",
            }

        all_controls = backend.get_child_controls(selected_dialog["hwnd"], limit=200)
        buttons = [
            c for c in all_controls
            if c["type"] == "button" and c.get("button_type") not in ("group_box",)
        ]
        digest = dialog_digest(selected_dialog, all_controls)

        return {
            "ok": True,
            "action": "observe",
            "dialogs_count": len(dialogs),
            "dialogs": dialogs,
            "dialog": selected_dialog,
            "controls": all_controls[:limit],
            "buttons": buttons,
            "layout_digest": digest,
            "main_window_disabled": main_disabled,
            "main_window_hwnd": main_hwnd,
            "next_action": "Choose an enabled button by control_id and call act with this layout_digest as expected_layout_digest",
        }

    elif action == "act":
        control_id = request.get("control_id")
        if type(control_id) is not int:
            raise ValueError("control_id is required and must be an integer")

        dialog_hwnd = request.get("dialog_hwnd") or request.get("dialog_id")
        button_hwnd = request.get("button_hwnd")
        expected_digest = request.get("expected_layout_digest")
        method = request.get("method", "BM_CLICK")
        if method not in ("BM_CLICK", "WM_COMMAND"):
            raise ValueError("method must be 'BM_CLICK' or 'WM_COMMAND'")

        # Pre-action live verification
        target_dialog = None
        if dialog_hwnd:
            for d in dialogs:
                if d["hwnd"] == dialog_hwnd:
                    target_dialog = d
                    break
        elif len(dialogs) == 1:
            target_dialog = dialogs[0]
            dialog_hwnd = target_dialog["hwnd"]

        if target_dialog is None:
            return {
                "ok": False,
                "state": "REFUSED_BEFORE_INPUT",
                "reason": "Target dialog window is no longer visible or present; observe current state",
            }

        current_controls = backend.get_child_controls(dialog_hwnd, limit=200)
        current_digest = dialog_digest(target_dialog, current_controls)
        if not isinstance(expected_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_digest):
            return {
                "ok": False,
                "state": "REFUSED_BEFORE_INPUT",
                "reason": "Use the exact 64-character expected_layout_digest returned by observe",
            }
        if current_digest != expected_digest:
            return {
                "ok": False,
                "state": "REFUSED_BEFORE_INPUT",
                "reason": "Dialog layout or controls changed since observation; observe again before acting",
            }

        # Locate the button control
        target_button = None
        for c in current_controls:
            if c["control_id"] == control_id:
                if button_hwnd is not None and c["hwnd"] != button_hwnd:
                    return {
                        "ok": False,
                        "state": "REFUSED_BEFORE_INPUT",
                        "reason": f"Button HWND changed from observed {button_hwnd} to current {c['hwnd']}; observe again before acting",
                    }
                if button_hwnd is None or c["hwnd"] == button_hwnd:
                    target_button = c
                    break

        if target_button is None:
            return {
                "ok": False,
                "state": "REFUSED_BEFORE_INPUT",
                "reason": f"Button with control_id {control_id} not found in dialog {dialog_hwnd}",
            }

        if target_button["type"] != "button" or target_button["class_name"].lower() != "button":
            return {
                "ok": False,
                "state": "REFUSED_BEFORE_INPUT",
                "reason": f"Control {control_id} is class '{target_button['class_name']}', not standard Windows button",
            }

        if not target_button["enabled"] or not target_button.get("visible", True):
            return {
                "ok": False,
                "state": "REFUSED_BEFORE_INPUT",
                "reason": f"Button with control_id {control_id} ({target_button.get('text', '')}) is disabled",
            }

        expected_text = request.get("expected_button_text")
        if expected_text is not None and target_button.get("text") != expected_text:
            return {
                "ok": False,
                "state": "REFUSED_BEFORE_INPUT",
                "reason": f"Button text changed from '{expected_text}' to '{target_button.get('text')}'; observe again before acting",
            }

        button_hwnd = target_button["hwnd"]

        # Send the action
        try:
            receipt = backend.send_button_action(
                dialog_hwnd=dialog_hwnd,
                button_hwnd=button_hwnd,
                control_id=control_id,
                method=method,
                timeout_ms=request.get("timeout_ms", 3000),
            )
            return {
                "ok": True,
                "state": "SUCCEEDED",
                "receipt": receipt,
                "control": {
                    "control_id": control_id,
                    "standard_id_name": target_button.get("standard_id_name"),
                    "text": target_button.get("text"),
                    "button_hwnd": button_hwnd,
                },
                "next_action": "Button invoked; re-observe dialogs to confirm dismissal or follow-up dialog",
            }
        except TimeoutError as err:
            return {
                "ok": False,
                "state": "UNKNOWN",
                "error": f"Native invocation timed out: {err}. Message may have been delivered; do not retry automatically",
                "control_id": control_id,
                "button_hwnd": button_hwnd,
            }
        except Exception as err:
            return {
                "ok": False,
                "state": "UNKNOWN",
                "error": f"Native invocation failed: {type(err).__name__}: {err}. Side effect may have occurred; do not retry automatically",
                "control_id": control_id,
                "button_hwnd": button_hwnd,
            }
