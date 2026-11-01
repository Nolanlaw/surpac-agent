"""Java Access Bridge semantics for a fresh helper on an owned private desktop.

Uses the user's loaded Java runtime and Oracle's public JAB 2.0.2 ABI. No DLLs
are distributed, no accessibility settings are changed, and no physical input,
clipboard, focus or input-desktop switching API is used.
"""
from __future__ import annotations
import ctypes as C
from ctypes import wintypes as W
import hashlib
import json
import os
from pathlib import Path
import re
import time

from .session import _process_identity

SUPPORTED_ACTIONS = frozenset({"click", "togglePopup", "expand", "collapse", "increment", "decrement", "activate", "respond"})


class Info(C.Structure):
    _fields_ = [("name", C.c_wchar * 1024), ("description", C.c_wchar * 1024),
                ("role", C.c_wchar * 256), ("role_en_US", C.c_wchar * 256),
                ("states", C.c_wchar * 256), ("states_en_US", C.c_wchar * 256),
                ("indexInParent", C.c_int), ("childrenCount", C.c_int),
                ("x", C.c_int), ("y", C.c_int), ("width", C.c_int), ("height", C.c_int),
                ("accessibleComponent", W.BOOL), ("accessibleAction", W.BOOL),
                ("accessibleSelection", W.BOOL), ("accessibleText", W.BOOL),
                ("accessibleInterfaces", W.BOOL)]


class ActionInfo(C.Structure):
    _fields_ = [("name", C.c_wchar * 256)]


class Actions(C.Structure):
    _fields_ = [("count", C.c_int), ("items", ActionInfo * 256)]


class ActionsToDo(C.Structure):
    _fields_ = [("count", C.c_int), ("items", ActionInfo * 32)]


class TextInfo(C.Structure):
    _fields_ = [("charCount", C.c_int), ("caretIndex", C.c_int), ("indexAtPoint", C.c_int)]


class GuiThreadInfo(C.Structure):
    _fields_ = [("cbSize", W.DWORD), ("flags", W.DWORD),
                ("hwndActive", W.HWND), ("hwndFocus", W.HWND),
                ("hwndCapture", W.HWND), ("hwndMenuOwner", W.HWND),
                ("hwndMoveSize", W.HWND), ("hwndCaret", W.HWND),
                ("rcCaret", W.RECT)]


def layout_digest(nodes):
    """Bind an action to the observed layout; transient focus/value states are excluded."""
    layout = [[n["path"], n["name"], n["description"], n["role"], n["children"],
               n.get("action_names", []), n.get("selection_options", [])] for n in nodes]
    return hashlib.sha256(json.dumps(layout, ensure_ascii=False, separators=(",", ":")).encode("utf8")).hexdigest()


def validate_request(request):
    if not isinstance(request, dict) or set(request) - {"session_id", "action", "window_id", "target", "text", "expected_layout_digest", "action_name", "selection_index", "selection_label"}:
        raise ValueError("Use only the advertised semantic control fields")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", str(request.get("session_id", ""))):
        raise ValueError("Use an exact owned session_id")
    action = request.get("action")
    if action not in ("windows", "observe", "invoke", "set_text", "select", "prepare", "capture", "close_window", "cancel_interaction"):
        raise ValueError("Only Java semantic controls are supported; no physical input or scripts")
    if action == "prepare" and set(request) != {"session_id", "action"}:
        raise ValueError("Private layout preparation accepts no caller window, coordinates or controls")
    if action == "capture" and (set(request) != {"session_id", "action", "window_id"} or request["window_id"] is None):
        raise ValueError("Window capture requires one explicit owned window_id and no controls or input")
    window = request.get("window_id")
    if window is not None and (type(window) is not int or window <= 0):
        raise ValueError("Use an exact returned window_id")
    if action in ("invoke", "set_text", "select", "close_window", "cancel_interaction"):
        if not re.fullmatch(r"[0-9a-f]{64}", str(request.get("expected_layout_digest", ""))):
            raise ValueError("Bind each action to the exact observed control layout")
        target = request.get("target")
        if not isinstance(target, dict) or set(target) != {"path", "name", "role"}:
            raise ValueError("Use the observed path, name and English role")
        path = target["path"]
        if not isinstance(path, list) or len(path) > 40 or any(type(i) is not int or i < 0 or i > 1000 for i in path):
            raise ValueError("Invalid observed control path")
        if not isinstance(target["name"], str) or not isinstance(target["role"], str):
            raise ValueError("Control name and role must be observed strings")
        if action in {"close_window", "cancel_interaction"} and (window is None or path or target["role"] not in {"frame", "dialog"}):
            raise ValueError("Close/cancel requires the exact observed root frame or dialog")
    if action == "set_text":
        if not isinstance(request.get("text"), str) or len(request["text"]) > 1023 or "\0" in request["text"]:
            raise ValueError("Use at most 1023 literal characters without NUL")
    elif "text" in request:
        raise ValueError("Text belongs only to set_text")
    if "action_name" in request and (action != "invoke" or request["action_name"] not in SUPPORTED_ACTIONS):
        raise ValueError("Use a supported advertised semantic action name; no focus or editing actions")
    if action == "select":
        if type(request.get("selection_index")) is not int or not 0 <= request["selection_index"] < 600:
            raise ValueError("Select one observed zero-based option index")
        if not isinstance(request.get("selection_label"), str) or len(request["selection_label"]) > 1024:
            raise ValueError("Bind selection to the exact observed option label")
    elif "selection_index" in request or "selection_label" in request:
        raise ValueError("Option index and label belong only to select")


def selection_options(nodes):
    """Derive actual option indices; a combo's sole popup child is NOT option 0."""
    for node in nodes:
        if not node.get("selection") or node["role"] not in {"list", "combo box", "page tab list"}:
            continue
        path = node["path"]
        if node["role"] == "combo box":
            lists = [n for n in nodes if n["role"] == "list" and n["path"][:len(path)] == path and len(n["path"]) > len(path)]
            if len(lists) != 1:
                continue
            path = lists[0]["path"]
        options = [dict(index=n["path"][-1], name=n["name"], role=n["role"], path=n["path"])
                   for n in nodes if len(n["path"]) == len(path) + 1 and n["path"][:-1] == path
                   and "enabled" in {s.strip() for s in n["states"].split(",")}]
        if options:
            node["selection_options"] = options
    return nodes


def validate_selection(nodes, target, index, label):
    matches = [n for n in nodes if all(n[k] == target[k] for k in ("path", "name", "role"))]
    options = matches[0].get("selection_options", []) if len(matches) == 1 else []
    if not any(o["index"] == index and o["name"] == label for o in options):
        raise ValueError("Selection index/label is absent or changed; use an observed option")


def owned_binding(root, session_id, probe=None):
    root = Path(root).resolve(strict=True)
    path = root / "runs/surpac-session" / session_id / "binding.json"
    if not path.resolve().is_relative_to(root):
        raise ValueError("Session binding escapes the project")
    binding = json.loads(path.read_text(encoding="utf8"))
    cwd = Path(binding["cwd"]).resolve(strict=True)
    if binding.get("session_id") != session_id or not cwd.is_relative_to(root):
        raise ValueError("Session belongs to another project")
    launch_path = cwd / "owned_launch.json"
    if not launch_path.resolve().is_relative_to(root):
        raise ValueError("Owned launch is redirected outside the project")
    launch = json.loads(launch_path.read_text(encoding="utf8"))
    identity = binding["identity"]
    actual = (probe or _process_identity)(identity["pid"])
    if not actual or actual[0] != identity["pid"] or actual[1] != identity["start_time"] or os.path.normcase(os.path.realpath(actual[2])) != os.path.normcase(os.path.realpath(identity["executable"])):
        raise ValueError("Surpac process generation changed; do not reuse old window identities")
    if Path(actual[2]).name.lower() != "surpac2.exe" or not launch.get("owned") or launch.get("pid") != identity["pid"]:
        raise ValueError("Only this project's newly owned Surpac copies are control targets")
    if not re.fullmatch(r"SurpacNative_[a-zA-Z0-9]+", str(launch.get("execution_desktop", ""))):
        raise ValueError("Semantic controls require a private native desktop; no host-window fallback")
    return binding, launch


def validate_target(info, target, operation):
    states = {s.strip() for s in info.states_en_US.split(",")}
    if info.name != target["name"] or info.role_en_US != target["role"]:
        raise ValueError("Control identity changed; observe again before acting")
    if not {"enabled", "showing"}.issubset(states):
        raise ValueError("Control is disabled or not showing in the current window")
    if operation == "set_text" and (info.role_en_US != "text" or "editable" not in states):
        raise ValueError("Only ordinary editable text fields can be set; password fields are excluded")
    if operation == "invoke" and info.role_en_US not in {"push button", "menu item", "menu", "check box", "radio button", "toggle button", "combo box", "spin box"}:
        raise ValueError("Only an advertised semantic click on a supported control is available; no clipboard/editing actions")
    if operation == "select" and (info.role_en_US not in {"list", "combo box", "page tab list"} or not info.accessibleSelection):
        raise ValueError("Only an observed list, combo box or tab selection is supported")


def bridge_library(pid):
    kernel = C.WinDLL("kernel32", use_last_error=True)
    psapi = C.WinDLL("psapi", use_last_error=True)
    kernel.OpenProcess.argtypes = [W.DWORD, W.BOOL, W.DWORD]
    kernel.OpenProcess.restype = W.HANDLE
    kernel.CloseHandle.argtypes = [W.HANDLE]
    psapi.EnumProcessModulesEx.argtypes = [W.HANDLE, C.POINTER(W.HMODULE), W.DWORD, C.POINTER(W.DWORD), W.DWORD]
    psapi.GetModuleFileNameExW.argtypes = [W.HANDLE, W.HMODULE, W.LPWSTR, W.DWORD]
    handle = kernel.OpenProcess(0x410, False, pid)
    if not handle:
        raise C.WinError(C.get_last_error())
    try:
        modules, size = (W.HMODULE * 2048)(), W.DWORD()
        if not psapi.EnumProcessModulesEx(handle, modules, C.sizeof(modules), C.byref(size), 3) or size.value > C.sizeof(modules):
            raise ValueError("Cannot read this Surpac process's complete Java module identity")
        for module in modules[:size.value // C.sizeof(W.HMODULE)]:
            buffer = C.create_unicode_buffer(32768)
            if psapi.GetModuleFileNameExW(handle, module, buffer, len(buffer)) and Path(buffer.value).name.lower() in {"java.dll", "jvm.dll"}:
                parent = Path(buffer.value).parent
                for base in (parent, parent.parent):
                    candidate = base / "WindowsAccessBridge-64.dll"
                    if candidate.is_file():
                        return candidate.resolve(strict=True)
    finally:
        kernel.CloseHandle(handle)
    raise ValueError("The actual loaded Java runtime has no 64-bit Access Bridge; no installation or global enablement was attempted")


class JabClient:
    """One ephemeral helper process; never run this on the MCP server thread."""
    def __init__(self, identity, launch, *, load_accessibility=True):
        if os.name != "nt":
            raise ValueError("Native Java controls require Windows x64")
        self.pid = identity["pid"]
        self.start_time = identity["start_time"]
        self.desktop_name = launch["execution_desktop"]
        u = self.u = C.WinDLL("user32", use_last_error=True)
        u.OpenDesktopW.argtypes = [W.LPCWSTR, W.DWORD, W.BOOL, W.DWORD]
        u.OpenDesktopW.restype = W.HANDLE
        u.OpenInputDesktop.argtypes = [W.DWORD, W.BOOL, W.DWORD]
        u.OpenInputDesktop.restype = W.HANDLE
        u.GetUserObjectInformationW.argtypes = [W.HANDLE, C.c_int, C.c_void_p, W.DWORD, C.POINTER(W.DWORD)]
        u.CloseDesktop.argtypes = [W.HANDLE]
        input_desktop = u.OpenInputDesktop(0, False, 1)
        if not input_desktop:
            raise ValueError("Cannot establish the current input-desktop boundary")
        name, required = C.create_unicode_buffer(512), W.DWORD()
        try:
            if not u.GetUserObjectInformationW(input_desktop, 2, name, C.sizeof(name), C.byref(required)):
                raise C.WinError(C.get_last_error())
            if name.value == self.desktop_name:
                raise ValueError("This private Surpac desktop is currently the input desktop; semantic automation will not run there")
        finally:
            u.CloseDesktop(input_desktop)
        self.desktop = u.OpenDesktopW(self.desktop_name, 0, False, 0xC7)
        u.SetThreadDesktop.argtypes = [W.HANDLE]
        if not self.desktop or not u.SetThreadDesktop(self.desktop):
            raise C.WinError(C.get_last_error())
        self.callback_type = C.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
        u.EnumDesktopWindows.argtypes = [W.HANDLE, self.callback_type, W.LPARAM]
        u.GetWindowThreadProcessId.argtypes = [W.HWND, C.POINTER(W.DWORD)]
        u.GetWindowThreadProcessId.restype = W.DWORD
        u.GetGUIThreadInfo.argtypes, u.GetGUIThreadInfo.restype = [W.DWORD, C.POINTER(GuiThreadInfo)], W.BOOL
        u.IsChild.argtypes, u.IsChild.restype = [W.HWND, W.HWND], W.BOOL
        u.GetClassNameW.argtypes = [W.HWND, W.LPWSTR, C.c_int]
        u.GetWindowTextW.argtypes = [W.HWND, W.LPWSTR, C.c_int]
        u.IsWindowVisible.argtypes = [W.HWND]
        u.IsWindowEnabled.argtypes = [W.HWND]
        u.PostMessageW.argtypes, u.PostMessageW.restype = [W.HWND, W.UINT, W.WPARAM, W.LPARAM], W.BOOL
        u.GetWindowRect.argtypes, u.GetWindowRect.restype = [W.HWND, C.POINTER(W.RECT)], W.BOOL
        u.ShowWindow.argtypes, u.ShowWindow.restype = [W.HWND, C.c_int], W.BOOL
        u.SetWindowPos.argtypes, u.SetWindowPos.restype = [W.HWND, W.HWND, C.c_int, C.c_int, C.c_int, C.c_int, W.UINT], W.BOOL
        u.PeekMessageW.argtypes = [C.POINTER(W.MSG), W.HWND, W.UINT, W.UINT, W.UINT]
        # Frame layout uses only USER32 on the verified private desktop. It
        # must also work for ordinary native sessions without an enabled JAB.
        if not load_accessibility:
            return
        self.dll_path = bridge_library(self.pid)
        self.jab = C.CDLL(str(self.dll_path))
        signatures = {
            "Windows_run": ([], None),
            "getAccessibleContextFromHWND": ([W.HWND, C.POINTER(C.c_long), C.POINTER(C.c_int64)], W.BOOL),
            "getAccessibleContextInfo": ([C.c_long, C.c_int64, C.POINTER(Info)], W.BOOL),
            "getAccessibleChildFromContext": ([C.c_long, C.c_int64, C.c_int], C.c_int64),
            "releaseJavaObject": ([C.c_long, C.c_int64], None),
            "getAccessibleActions": ([C.c_long, C.c_int64, C.POINTER(Actions)], W.BOOL),
            "doAccessibleActions": ([C.c_long, C.c_int64, C.POINTER(ActionsToDo), C.POINTER(C.c_int)], W.BOOL),
            "getAccessibleTextInfo": ([C.c_long, C.c_int64, C.POINTER(TextInfo), C.c_int, C.c_int], W.BOOL),
            "getAccessibleTextRange": ([C.c_long, C.c_int64, C.c_int, C.c_int, W.LPWSTR, C.c_short], W.BOOL),
            "setTextContents": ([C.c_long, C.c_int64, W.LPCWSTR], W.BOOL),
            "addAccessibleSelectionFromContext": ([C.c_long, C.c_int64, C.c_int], None),
            "getAccessibleSelectionFromContext": ([C.c_long, C.c_int64, C.c_int], C.c_int64),
            "getAccessibleSelectionCountFromContext": ([C.c_long, C.c_int64], C.c_int),
            "isAccessibleChildSelectedFromContext": ([C.c_long, C.c_int64, C.c_int], W.BOOL),
        }
        for function, (arguments, result) in signatures.items():
            getattr(self.jab, function).argtypes, getattr(self.jab, function).restype = arguments, result
        focus = getattr(self.jab, "requestFocus", None)
        if focus is not None:
            focus.argtypes, focus.restype = [C.c_long, C.c_int64], W.BOOL
        self.jab.Windows_run()
        self.vm = C.c_long()

    def windows(self):
        found = []
        @self.callback_type
        def collect(hwnd, unused):
            pid = W.DWORD()
            self.u.GetWindowThreadProcessId(hwnd, C.byref(pid))
            if pid.value != self.pid or not self.u.IsWindowVisible(hwnd):
                return True
            cls, title = C.create_unicode_buffer(128), C.create_unicode_buffer(1024)
            self.u.GetClassNameW(hwnd, cls, len(cls))
            if cls.value in {"SunAwtFrame", "SunAwtDialog", "SunAwtWindow"}:
                self.u.GetWindowTextW(hwnd, title, len(title))
                found.append({"window_id": int(hwnd), "title": title.value, "class": cls.value})
            return True
        if not self.u.EnumDesktopWindows(self.desktop, collect, 0):
            raise C.WinError(C.get_last_error())
        return found

    def request_close(self, hwnd):
        """Queue an ordinary WM_CLOSE; native save prompts remain observable."""
        current = self.windows()
        targets = [w for w in current if w["window_id"] == hwnd
                   and w["class"] in {"SunAwtFrame", "SunAwtDialog"}]
        actual = _process_identity(self.pid)
        owner = W.DWORD()
        self.u.GetWindowThreadProcessId(hwnd, C.byref(owner))
        if (len(targets) != 1 or not actual or actual[0] != self.pid
                or actual[1] != self.start_time or owner.value != self.pid):
            raise ValueError("Owned process/window generation changed before normal close")
        if not self.u.IsWindowEnabled(hwnd):
            raise ValueError("Window is blocked by a modal; observe and finish that dialog first")
        if not self.u.PostMessageW(hwnd, 0x0010, 0, 0):
            raise C.WinError(C.get_last_error())
        return dict(api_returned=True, close_requested=True, window_closed_verified=False,
                    window_id=hwnd, physical_input_sent=False, input_desktop_switch_sent=False,
                    foreground_forced=False)

    def request_cancel(self, hwnd):
        """Post one fixed Escape pair to this private window's existing focus.

        This is a window message, not SendInput or a host key stroke. Never
        changes focus or chooses a foreign thread's focused window. Delivery
        does not establish that the native function ended or undid edits.
        """
        targets = [w for w in self.windows() if w["window_id"] == hwnd
                   and w["class"] in {"SunAwtFrame", "SunAwtDialog"}]
        actual = _process_identity(self.pid)
        owner = W.DWORD()
        thread = self.u.GetWindowThreadProcessId(hwnd, C.byref(owner))
        if (len(targets) != 1 or not actual or actual[0] != self.pid
                or actual[1] != self.start_time or owner.value != self.pid or not thread):
            raise ValueError("Owned process/window generation changed before cancel")
        if not self.u.IsWindowEnabled(hwnd):
            raise ValueError("Window is blocked by a modal; observe that dialog first")
        gui = GuiThreadInfo()
        gui.cbSize = C.sizeof(gui)
        if not self.u.GetGUIThreadInfo(thread, C.byref(gui)):
            raise C.WinError(C.get_last_error())
        target = gui.hwndFocus
        target_owner = W.DWORD()
        target_thread = self.u.GetWindowThreadProcessId(target, C.byref(target_owner)) if target else 0
        if (not target or target_owner.value != self.pid or target_thread != thread
                or (target != hwnd and not self.u.IsChild(hwnd, target))):
            raise ValueError("No existing focused control belongs to this exact private window/thread")
        # Recheck generation immediately before the first message. No focus
        # attachment, keyboard-state modification or broadcast fallback.
        actual = _process_identity(self.pid)
        if not actual or actual[0] != self.pid or actual[1] != self.start_time:
            raise ValueError("Owned process generation changed before cancel delivery")
        scan = 1 | (1 << 16)  # Escape, one press; no modifiers or caller keys.
        if not self.u.PostMessageW(target, 0x0100, 0x1B, scan):
            raise C.WinError(C.get_last_error())
        if not self.u.PostMessageW(target, 0x0101, 0x1B, scan | (1 << 30) | (1 << 31)):
            raise C.WinError(C.get_last_error())
        return dict(api_returned=True, cancel_requested=True, native_finished_verified=False,
                    window_id=hwnd, target_window_id=int(target),
                    physical_input_sent=False, input_desktop_switch_sent=False,
                    foreground_forced=False, transport="PRIVATE_WINDOW_MESSAGE_ESCAPE")

    def prepare_layout(self):
        """Repair only an undersized owned private frame, without activation."""
        windows = self.windows()
        frames = [window for window in windows if window["class"] == "SunAwtFrame"]
        if len(frames) != 1 or any(window["class"] in {"SunAwtDialog", "SunAwtWindow"} for window in windows):
            raise ValueError("Prepare one owned frame with no unfinished dialog or popup")
        actual = _process_identity(self.pid)
        if not actual or actual[1] != self.start_time:
            raise ValueError("Owned process generation changed before private layout preparation")
        hwnd = frames[0]["window_id"]
        owner = W.DWORD()
        self.u.GetWindowThreadProcessId(hwnd, C.byref(owner))
        if owner.value != self.pid:
            raise ValueError("Private frame ownership changed; observe again")
        rect = W.RECT()
        if not self.u.GetWindowRect(hwnd, C.byref(rect)):
            raise C.WinError(C.get_last_error())
        before = [rect.left, rect.top, rect.right, rect.bottom]
        changed = rect.right - rect.left < 640 or rect.bottom - rect.top < 480
        if changed:
            self.u.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE; never switches desktops.
            # NOMOVE | NOZORDER | NOACTIVATE | SHOWWINDOW, on this private frame only.
            if not self.u.SetWindowPos(hwnd, None, 0, 0, 1280, 900, 0x56):
                raise C.WinError(C.get_last_error())
            if not self.u.GetWindowRect(hwnd, C.byref(rect)):
                raise C.WinError(C.get_last_error())
            if rect.right - rect.left < 640 or rect.bottom - rect.top < 480:
                raise ValueError("Owned private frame did not reach a usable size; reconcile layout")
        return dict(state="WINDOW_LAYOUT_READY", window_id=hwnd, changed=changed, before=before,
                    after=[rect.left, rect.top, rect.right, rect.bottom], physical_input_sent=False,
                    input_desktop_switch_sent=False, foreground_forced=False)

    def attach(self, hwnd):
        context, deadline = C.c_int64(), time.monotonic() + 10
        while time.monotonic() < deadline:
            message = W.MSG()
            while self.u.PeekMessageW(C.byref(message), None, 0, 0, 1):
                self.u.TranslateMessage(C.byref(message))
                self.u.DispatchMessageW(C.byref(message))
            if self.jab.getAccessibleContextFromHWND(hwnd, C.byref(self.vm), C.byref(context)) and context.value:
                return context.value
            time.sleep(.03)
        raise ValueError("The selected window did not return a Java accessible context. It may be an unsupported window or a modal action blocking the bridge; reconcile the original action/window first. Do not start duplicate work, run jabswitch or use the host cursor")

    def focus_editable_field(self, context, info):
        """Give a field Java component focus inside this verified private window.

        Native file fields commit on focus loss. Merely changing their Swing
        document leaves linked object/ID choices stale. This calls the public
        JAB component API only; no host input, foreground call or desktop switch.
        """
        states = set(info.states_en_US.split(","))
        if "focused" in states:
            return False
        focus = getattr(self.jab, "requestFocus", None)
        if "focusable" not in states or focus is None or not focus(self.vm, context):
            raise ValueError("Editable field could not receive private Java component focus; use native form parameters or another observed control before writing")
        deadline = time.monotonic() + 1
        while True:
            if "focused" in self.info(context).states_en_US.split(","):
                return True
            if time.monotonic() >= deadline:
                raise ValueError("Private Java field focus was not confirmed; no text was written")
            time.sleep(.02)

    def info(self, context):
        info = Info()
        if not self.jab.getAccessibleContextInfo(self.vm, context, C.byref(info)):
            raise ValueError("Java control changed or cannot be read; observe again")
        return info

    def text(self, context):
        info = TextInfo()
        if not self.jab.getAccessibleTextInfo(self.vm, context, C.byref(info), 0, 0) or info.charCount < 0 or info.charCount > 1023:
            return None
        if not info.charCount:
            return ""
        buffer = C.create_unicode_buffer(1024)
        return buffer.value if self.jab.getAccessibleTextRange(self.vm, context, 0, info.charCount - 1, buffer, 1024) else None

    def actions(self, context):
        advertised = Actions()
        if not self.jab.getAccessibleActions(self.vm, context, C.byref(advertised)):
            return []
        if not 0 <= advertised.count <= 256:
            raise ValueError("Java action list is incomplete; do not act on it")
        return [advertised.items[i].name for i in range(advertised.count)]

    def selection(self, context):
        count = self.jab.getAccessibleSelectionCountFromContext(self.vm, context)
        if not 0 <= count <= 128:
            raise ValueError("Java selection is too large or unavailable; observe a narrower control")
        selected = []
        for i in range(count):
            item = self.jab.getAccessibleSelectionFromContext(self.vm, context, i)
            if not item:
                raise ValueError("Java selection changed while reading; observe again")
            try:
                info = self.info(item)
                selected.append(dict(name=info.name, role=info.role_en_US, index=info.indexInParent))
            finally:
                self.jab.releaseJavaObject(self.vm, item)
        return selected

    def observe(self, root):
        nodes, truncated = [], False
        def walk(context, path=(), depth=0):
            nonlocal truncated
            try:
                if depth > 35 or len(nodes) >= 1200:
                    truncated = True
                    return
                info = self.info(context)
                node = dict(path=list(path), name=info.name[:300], description=info.description[:300],
                            role=info.role_en_US, states=info.states_en_US, children=info.childrenCount,
                            action=bool(info.accessibleAction), text=bool(info.accessibleText), selection=bool(info.accessibleSelection))
                if info.role_en_US == "text" and info.accessibleText:
                    node["value"] = self.text(context)
                if info.accessibleAction and "password" not in info.role_en_US:
                    node["action_names"] = [name for name in self.actions(context) if name in SUPPORTED_ACTIONS]
                if info.accessibleSelection and info.role_en_US in {"list", "combo box", "page tab list"}:
                    try:
                        node["selected_items"] = self.selection(context)
                        node["selection_readback_available"] = True
                    except ValueError as error:
                        # Some empty native attribute browsers advertise a
                        # selection but return a null item. Keep that unknown;
                        # it must not suppress unrelated form controls. Actual
                        # select actions still require full before/after readback.
                        node["selection_readback_available"] = False
                        node["selection_readback_error"] = str(error)
                if "password" in info.role_en_US:
                    node["value_redacted"] = True
                nodes.append(node)
                for i in range(min(max(info.childrenCount, 0), 600)):
                    child = self.jab.getAccessibleChildFromContext(self.vm, context, i)
                    if child:
                        walk(child, path + (i,), depth + 1)
                if info.childrenCount > 600:
                    truncated = True
            finally:
                self.jab.releaseJavaObject(self.vm, context)
        walk(root)
        return selection_options(nodes), truncated

    def act(self, root, target, operation, value, action_name="click", selection_index=None, selection_label=None):
        context = root
        try:
            for index in target["path"]:
                info = self.info(context)
                if index >= info.childrenCount:
                    raise ValueError("Control path is no longer present; observe again")
                child = self.jab.getAccessibleChildFromContext(self.vm, context, index)
                if not child:
                    raise ValueError("Control path changed; observe again")
                self.jab.releaseJavaObject(self.vm, context)
                context = child
            info = self.info(context)
            validate_target(info, target, operation)
            if operation == "set_text":
                focused = self.focus_editable_field(context, info)
                validate_target(self.info(context), target, operation)
                before = self.text(context)
                returned = bool(self.jab.setTextContents(self.vm, context, value))
                after = self.text(context)
                if not returned:
                    raise ValueError("Java field API did not acknowledge text input; observe before further action")
                # Native forms legitimately translate case (constraint formulas
                # to lower-case, file fields to upper-case). Preserve the exact
                # observed value rather than losing it behind an UNKNOWN error.
                # The owning Agent must decide whether normalization is intended.
                return dict(api_returned=True, before=before, after=after, requested_text=value,
                            text_readback_exact=after == value, target=target, action="set_text",
                            private_component_focus_acquired=focused,
                            foreground_forced=False)
            if operation == "select":
                before = self.selection(context)
                self.jab.addAccessibleSelectionFromContext(self.vm, context, selection_index)
                after = self.selection(context)
                selected = bool(self.jab.isAccessibleChildSelectedFromContext(self.vm, context, selection_index))
                verified = selected and any(n["name"] == selection_label for n in after)
                return dict(api_returned=verified, selection_readback_verified=verified, before=before, after=after,
                            selection_index=selection_index, selection_label=selection_label, target=target, action="select")
            if action_name not in self.actions(context):
                raise ValueError("This control does not advertise the requested semantic action; no simulated mouse fallback")
            todo, failed = ActionsToDo(), C.c_int(-1)
            todo.count, todo.items[0].name = 1, action_name
            returned = bool(self.jab.doAccessibleActions(self.vm, context, C.byref(todo), C.byref(failed)))
            return dict(api_returned=returned, failure_index=failed.value, target=target, action=action_name)
        finally:
            self.jab.releaseJavaObject(self.vm, context)


def execute(root, request):
    validate_request(request)
    binding, launch = owned_binding(root, request["session_id"])
    if request["action"] == "prepare":
        return JabClient(binding["identity"], launch, load_accessibility=False).prepare_layout()
    client = (JabClient(binding["identity"], launch, load_accessibility=False)
              if request["action"] == "capture" else JabClient(binding["identity"], launch))
    windows = client.windows()
    if not windows:
        raise ValueError("No visible owned Java Surpac window is available")
    if request.get("window_id"):
        selected = [w for w in windows if w["window_id"] == request["window_id"]]
    else:
        selected = [w for w in windows if w["class"] == "SunAwtWindow"] or [w for w in windows if w["class"] == "SunAwtDialog"] or [w for w in windows if w["class"] == "SunAwtFrame"]
        if request["action"] == "windows":
            selected = selected[:1]
    if len(selected) != 1:
        if request["action"] == "observe" and not request.get("window_id"):
            return dict(state="WINDOW_SELECTION_REQUIRED", windows=windows,
                        physical_input_sent=False, input_desktop_switch_sent=False,
                        next_action="Choose the intended owned window_id and observe it; no window was selected or acted on.")
        raise ValueError("Select one current owned window_id from " + json.dumps(windows, ensure_ascii=False))
    window = selected[0]["window_id"]
    if request["action"] == "capture":
        import base64
        from .window_capture import capture_window_png
        pixels = capture_window_png(client, window)
        after_binding, _ = owned_binding(root, request["session_id"])
        if after_binding["identity"] != binding["identity"] or selected[0] not in client.windows():
            raise ValueError("Owned window changed during capture; observe again")
        return dict(window_id=window, window=selected[0], png_base64=base64.b64encode(pixels).decode("ascii"),
                    pid=binding["identity"]["pid"], process_start_time=str(binding["identity"]["start_time"]),
                    physical_input_sent=False, input_desktop_switch_sent=False, foreground_forced=False)
    context = client.attach(window)
    result = dict(window_id=window, vm_id=client.vm.value, windows=windows,
                  execution_desktop=launch["execution_desktop"], java_bridge_dll=str(client.dll_path),
                  physical_input_sent=False, input_desktop_switch_sent=False)
    if request["action"] == "windows":
        client.jab.releaseJavaObject(client.vm, context)
    elif request["action"] == "observe":
        result["nodes"], result["truncated"] = client.observe(context)
        result["layout_digest"] = layout_digest(result["nodes"])
    else:
        if not client.u.IsWindowEnabled(window):
            client.jab.releaseJavaObject(client.vm, context)
            raise ValueError("Window is blocked by another owned dialog; observe the dialog first")
        current_nodes, truncated = client.observe(context)
        if truncated or layout_digest(current_nodes) != request["expected_layout_digest"]:
            raise ValueError("Control layout changed or is incomplete; observe again before acting")
        if request["action"] == "select":
            validate_selection(current_nodes, request["target"], request["selection_index"], request["selection_label"])
        context = client.attach(window)
        if request["action"] in {"close_window", "cancel_interaction"}:
            try:
                validate_target(client.info(context), request["target"], request["action"])
            finally:
                client.jab.releaseJavaObject(client.vm, context)
            owned_binding(root, request["session_id"])
            result.update(client.request_close(window) if request["action"] == "close_window"
                          else client.request_cancel(window))
            return result
        result.update(client.act(context, request["target"], request["action"], request.get("text"),
                                 request.get("action_name", "click"), request.get("selection_index"), request.get("selection_label")))
    return result
