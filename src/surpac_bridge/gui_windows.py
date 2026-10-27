"""Surpac-only Windows GUI input using pinned public libraries."""
from __future__ import annotations
import ctypes
from pathlib import Path
from typing import Any, Callable
from .session import SessionIdentity, SessionIdentityError, _process_identity, _validate_identity

# Allowed non-modifier keys and their Windows Virtual-Key (VK) codes
_ALLOWED_SPECIAL_KEYS: dict[str, int] = {
    "ENTER": 0x0D,
    "RETURN": 0x0D,
    "TAB": 0x09,
    "ESC": 0x1B,
    "ESCAPE": 0x1B,
    "UP": 0x26,
    "ARROWUP": 0x26,
    "DOWN": 0x28,
    "ARROWDOWN": 0x28,
    "LEFT": 0x25,
    "ARROWLEFT": 0x25,
    "RIGHT": 0x27,
    "ARROWRIGHT": 0x27,
    "HOME": 0x24,
    "END": 0x23,
    "PAGEUP": 0x21,
    "PGUP": 0x21,
    "PAGEDOWN": 0x22,
    "PGDN": 0x22,
    "BACKSPACE": 0x08,
    "BKSP": 0x08,
    "BS": 0x08,
    "DELETE": 0x2E,
    "DEL": 0x2E,
}
# Add F1..F12 (VK 0x70 .. 0x7B)
for _i in range(1, 13):
    _ALLOWED_SPECIAL_KEYS[f"F{_i}"] = 0x70 + (_i - 1)

# Allowed chord modifiers and their VK codes
_ALLOWED_MODIFIERS: dict[str, int] = {
    "CTRL": 0x11,
    "CONTROL": 0x11,
    "ALT": 0x12,
    "MENU": 0x12,
    "SHIFT": 0x10,
}

# Explicitly denied keys and substring markers (Windows keys, task switches, launch chords)
_DENIED_KEY_MARKERS = {
    "WIN",
    "LWIN",
    "RWIN",
    "WINDOWS",
    "SUPER",
    "META",
}
_DENIED_CHORDS = {
    ("ALT", "TAB"),
    ("CTRL", "ESC"),
    ("ALT", "ESC"),
    ("CTRL", "ALT", "DEL"),
    ("CTRL", "ALT", "DELETE"),
}

# Maximum controls enumerated per window and maximum text length per control
_MAX_CONTROLS = 100
_MAX_CONTROL_TEXT_LEN = 200


class RealOsInputDriver:
    """Thin adapter over the pinned pywin32/pywinauto/Pillow packages."""
    def __init__(self):
        import win32api
        import win32gui
        import win32process
        from pywinauto import mouse, keyboard
        from pywinauto.controls.hwndwrapper import HwndWrapper
        from PIL import ImageGrab
        self.api, self.gui, self.process = win32api, win32gui, win32process
        self.mouse, self.keyboard, self.wrapper, self.grab = mouse, keyboard, HwndWrapper, ImageGrab
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)

    def enum_top_level_windows(self):
        values = []
        self.gui.EnumWindows(lambda hwnd, _: values.append(hwnd), None)
        return values

    def is_window(self, hwnd):
        return bool(self.gui.IsWindow(hwnd))

    def is_window_visible(self, hwnd):
        return bool(self.gui.IsWindowVisible(hwnd))

    def is_window_enabled(self, hwnd):
        return bool(self.gui.IsWindowEnabled(hwnd))

    def get_window_pid(self, hwnd):
        return int(self.process.GetWindowThreadProcessId(hwnd)[1]) if hwnd else 0

    def get_window_text(self, hwnd):
        # Bound reads even when the external application is busy.
        from ctypes import wintypes
        buffer = ctypes.create_unicode_buffer(201)
        result = ctypes.c_size_t()
        fn = self.user32.SendMessageTimeoutW
        fn.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
                       wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
        fn.restype = wintypes.LPARAM
        if not fn(hwnd, 0x000D, len(buffer), ctypes.addressof(buffer), 0x0002, 100, ctypes.byref(result)):
            return ""
        return buffer.value

    def get_class_name(self, hwnd):
        return self.gui.GetClassName(hwnd)

    def get_window_rect(self, hwnd):
        return list(self.gui.GetWindowRect(hwnd))

    def get_foreground_window(self):
        return int(self.gui.GetForegroundWindow())

    def get_thread_focus(self, hwnd):
        from ctypes import wintypes
        class Info(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("active", wintypes.HWND), ("focus", wintypes.HWND),
                ("capture", wintypes.HWND), ("menu", wintypes.HWND),
                ("move", wintypes.HWND), ("caret", wintypes.HWND), ("rect", wintypes.RECT)]
        value = Info()
        value.cbSize = ctypes.sizeof(value)
        thread_id = self.process.GetWindowThreadProcessId(hwnd)[0]
        if not self.user32.GetGUIThreadInfo(thread_id, ctypes.byref(value)):
            raise RuntimeError("Current Surpac focus could not be read")
        return int(value.focus or 0)

    def enum_child_windows(self, hwnd):
        values = []
        def collect(child, unused):
            if len(values) < 100:
                values.append(child)
            return True
        self.gui.EnumChildWindows(hwnd, collect, None)
        return values

    def window_from_point(self, x, y):
        return int(self.gui.WindowFromPoint((x, y)))

    def set_focus(self, hwnd):
        self.wrapper(hwnd).set_focus()

    def mouse_click(self, button, coords):
        self.mouse.click(button=button, coords=coords)

    def mouse_double_click(self, button, coords):
        self.mouse.double_click(button=button, coords=coords)

    def mouse_move(self, coords):
        self.mouse.move(coords=coords)

    def mouse_press(self, button, coords):
        self.mouse.press(button=button, coords=coords)

    def mouse_release(self, button, coords):
        self.mouse.release(button=button, coords=coords)

    def mouse_scroll(self, coords, steps):
        self.mouse.scroll(coords=coords, wheel_dist=steps)

    def key_down(self, vk):
        self.keyboard.VirtualKeyAction(vk, down=True, up=False).run()

    def key_up(self, vk):
        self.keyboard.VirtualKeyAction(vk, down=False, up=True).run()

    def send_unicode_char(self, char):
        self.keyboard.KeyAction(char).run()

    def grab_window(self, hwnd):
        return self.grab.grab(window=hwnd)

    def get_capture_rect(self, hwnd):
        # Pillow's HWND capture is a client-area bitmap. Its pixel dimensions
        # may differ under DPI virtualization; map via the actual screen frame.
        left, top, right, bottom = self.gui.GetClientRect(hwnd)
        a = self.gui.ClientToScreen(hwnd, (left, top))
        b = self.gui.ClientToScreen(hwnd, (right, bottom))
        return [a[0], a[1], b[0], b[1]]


class WindowsGuiBackend:
    """Windows GUI driver bound to one specific Surpac session generation."""

    def __init__(
        self,
        identity: dict | SessionIdentity,
        driver: Any | None = None,
        validator: Callable[[SessionIdentity], None] | None = None,
    ):
        if isinstance(identity, dict):
            self.identity = SessionIdentity(
                session_id=str(identity["session_id"]),
                pid=int(identity["pid"]),
                start_time=int(identity["start_time"]),
                executable=str(identity["executable"]),
                version=str(identity.get("version", "2020")),
                port=int(identity.get("port", 0)),
                project_root=identity.get("project_root"),
                owned=bool(identity.get("owned", False)),
            )
        elif isinstance(identity, SessionIdentity):
            self.identity = identity
        else:
            raise TypeError("identity must be a dict or SessionIdentity")

        self._driver = driver or RealOsInputDriver()
        self._validator = validator or _validate_identity

        # Initial validation of the session identity
        self._validate_bound_identity()

    def _validate_bound_identity(self) -> None:
        """Verify process generation and executable integrity."""
        self._validator(self.identity)

    def windows(self) -> list[dict]:
        """Enumerate only visible top-level windows whose PID is exact bound Surpac PID.

        Returns window dicts with physical pixel rect and focus information.
        """
        self._validate_bound_identity()

        matching_windows: list[dict] = []
        top_hwnds = self._driver.enum_top_level_windows()
        current_fg = self._driver.get_foreground_window()

        for hwnd in top_hwnds:
            if not self._driver.is_window_visible(hwnd):
                continue
            win_pid = self._driver.get_window_pid(hwnd)
            if win_pid != self.identity.pid:
                continue

            rect = self._driver.get_window_rect(hwnd)
            title = self._driver.get_window_text(hwnd)
            class_name = self._driver.get_class_name(hwnd)
            enabled = self._driver.is_window_enabled(hwnd)
            foreground = (hwnd == current_fg)
            focus_hwnd = self._driver.get_thread_focus(hwnd)

            matching_windows.append(
                {
                    "hwnd": hwnd,
                    "pid": win_pid,
                    "title": title,
                    "class_name": class_name,
                    "rect": rect,
                    "enabled": enabled,
                    "foreground": foreground,
                    "focus_hwnd": focus_hwnd,
                }
            )

        return matching_windows

    def observe(self, hwnd: int, image_path: str) -> dict:
        """Observe window, bounded same-PID controls, and capture PNG screenshot.

        Revalidates bound identity, bounds controls to 100, and limits text to 200 chars.
        """
        self._validate_bound_identity()

        if not self._driver.is_window(hwnd):
            raise SessionIdentityError(f"Window {hwnd} does not exist")

        win_pid = self._driver.get_window_pid(hwnd)
        if win_pid != self.identity.pid:
            raise SessionIdentityError(
                f"Window {hwnd} belongs to PID {win_pid}, not bound PID {self.identity.pid}"
            )

        rect = self._driver.get_window_rect(hwnd)
        title = self._driver.get_window_text(hwnd)
        class_name = self._driver.get_class_name(hwnd)
        enabled = self._driver.is_window_enabled(hwnd)
        current_fg = self._driver.get_foreground_window()
        foreground = (hwnd == current_fg)
        focus_hwnd = self._driver.get_thread_focus(hwnd)

        # Enumerate same-PID child controls bounded to _MAX_CONTROLS
        controls: list[dict] = []
        all_children = self._driver.enum_child_windows(hwnd)
        for child_hwnd in all_children:
            if len(controls) >= _MAX_CONTROLS:
                break
            child_pid = self._driver.get_window_pid(child_hwnd)
            if child_pid != self.identity.pid:
                continue

            ctrl_class = self._driver.get_class_name(child_hwnd)
            ctrl_text = self._driver.get_window_text(child_hwnd)
            if len(ctrl_text) > _MAX_CONTROL_TEXT_LEN:
                ctrl_text = ctrl_text[:_MAX_CONTROL_TEXT_LEN]

            ctrl_rect = self._driver.get_window_rect(child_hwnd)
            ctrl_enabled = self._driver.is_window_enabled(child_hwnd)
            ctrl_visible = self._driver.is_window_visible(child_hwnd)

            controls.append(
                {
                    "hwnd": child_hwnd,
                    "pid": child_pid,
                    "class_name": ctrl_class,
                    "text": ctrl_text,
                    "rect": ctrl_rect,
                    "enabled": ctrl_enabled,
                    "visible": ctrl_visible,
                }
            )

        # Screenshot capture
        img = self._driver.grab_window(hwnd)
        save_path = Path(image_path)
        save_path.parent.mkdir(parents=True, exist_ok=True)
        img.save(str(save_path), "PNG")

        image_info = {
            "width": getattr(img, "width", 0),
            "height": getattr(img, "height", 0),
            "path": str(save_path),
            "capture_kind": "pil_imagegrab_window",
            "limits": "desktop_window_capture_only",
        }

        return {
            "window": {"hwnd": hwnd, "pid": self.identity.pid, "title": title,
                "class_name": class_name, "rect": rect, "enabled": enabled,
                "foreground": foreground, "focus_hwnd": focus_hwnd},
            "capture": "pil_imagegrab_window",
            "image_screen_rect": self._driver.get_capture_rect(hwnd) if hasattr(self._driver, "get_capture_rect") else rect,
            "hwnd": hwnd,
            "pid": self.identity.pid,
            "title": title,
            "class_name": class_name,
            "rect": rect,
            "enabled": enabled,
            "foreground": foreground,
            "focus_hwnd": focus_hwnd,
            "controls": controls,
            "image": image_info,
        }

    def focus(self, hwnd: int) -> None:
        """Set focus to window and verify foreground belongs to bound PID without bypass."""
        self._validate_bound_identity()

        if not self._driver.is_window(hwnd):
            raise SessionIdentityError(f"Window {hwnd} does not exist")

        win_pid = self._driver.get_window_pid(hwnd)
        if win_pid != self.identity.pid:
            raise SessionIdentityError(
                f"Window {hwnd} belongs to PID {win_pid}, not bound PID {self.identity.pid}"
            )

        self._driver.set_focus(hwnd)

        # Verify foreground window belongs to the same bound PID
        fg_hwnd = self._driver.get_foreground_window()
        fg_pid = self._driver.get_window_pid(fg_hwnd)
        if fg_pid != self.identity.pid:
            raise RuntimeError(
                f"Foreground window {fg_hwnd} belongs to PID {fg_pid}, not bound PID {self.identity.pid}; "
                "no foreground protection bypass attempted"
            )

    def act(self, hwnd: int, expected: dict, action: dict) -> dict:
        """Perform one validated UI action against the target window.

        Enforces:
        - Exact identity revalidation
        - Window exists and belongs to bound PID
        - Window is enabled
        - currentrect == expected.rect
        - Foreground belongs to same PID
        - Coordinate inputs check WindowFromPoint for occlusions
        - type_text checks focus match and rejects control chars/non-BMP
        - key checks allowlist and chord syntax, guaranteed modifier release on error
        """
        self._validate_bound_identity()

        if not self._driver.is_window(hwnd):
            raise SessionIdentityError(f"Window {hwnd} does not exist")

        win_pid = self._driver.get_window_pid(hwnd)
        if win_pid != self.identity.pid:
            raise SessionIdentityError(
                f"Window {hwnd} belongs to PID {win_pid}, not bound PID {self.identity.pid}"
            )

        if not self._driver.is_window_enabled(hwnd):
            raise RuntimeError(f"Target window {hwnd} is disabled")

        # Stale rect verification
        current_rect = self._driver.get_window_rect(hwnd)
        expected_rect = expected.get("rect")
        if expected_rect is not None and list(current_rect) != list(expected_rect):
            raise RuntimeError(
                f"Stale rect: expected {expected_rect}, current {current_rect}"
            )

        # Foreground must belong to bound PID
        fg_hwnd = self._driver.get_foreground_window()
        fg_pid = self._driver.get_window_pid(fg_hwnd)
        if fg_pid != self.identity.pid:
            raise RuntimeError(
                f"Foreground window {fg_hwnd} belongs to PID {fg_pid}, not bound PID {self.identity.pid}"
            )

        kind = action.get("kind")
        if not kind or not isinstance(kind, str):
            raise ValueError("action must contain a string 'kind'")

        if kind == "type_text":
            self._act_type_text(hwnd, expected, action)
        elif kind == "click":
            self._act_click(hwnd, current_rect, action)
        elif kind == "move":
            self._act_move(hwnd, current_rect, action)
        elif kind == "scroll":
            self._act_scroll(hwnd, current_rect, action)
        elif kind == "drag":
            self._act_drag(hwnd, current_rect, action)
        elif kind == "key":
            self._act_key(hwnd, expected, action)
        else:
            raise ValueError(f"Unsupported action kind: {kind}")

        return {
            "input_sent": True,
            "action_kind": kind,
        }

    def _act_type_text(self, hwnd: int, expected: dict, action: dict) -> None:
        """Validate focus and type literal text without pywinauto syntax parsing."""
        if "focus_hwnd" not in expected:
            raise ValueError("type_text requires expected['focus_hwnd']")
        expected_focus = expected["focus_hwnd"]
        current_focus = self._driver.get_thread_focus(hwnd)

        if current_focus != expected_focus:
            raise RuntimeError(
                f"Focus changed: expected focus {expected_focus}, current focus {current_focus}"
            )

        focus_pid = self._driver.get_window_pid(current_focus)
        if focus_pid != self.identity.pid:
            raise RuntimeError(
                f"Current focus window {current_focus} belongs to PID {focus_pid}, "
                f"not bound PID {self.identity.pid}"
            )

        text = action.get("text")
        if not isinstance(text, str):
            raise ValueError("type_text requires 'text' string")

        # Validate literal text constraints:
        # Reject control characters (ASCII < 32 or 127), newlines, tabs
        # Reject non-BMP unicode characters (> 0xFFFF)
        for c in text:
            code = ord(c)
            if code < 32 or code == 127 or c in ("\n", "\r", "\t"):
                raise ValueError(
                    f"type_text rejects control characters, newlines, and tabs (got {c!r}); use key action instead"
                )
            if code > 0xFFFF:
                raise ValueError(
                    f"Non-BMP character {c!r} (U+{code:04X}) rejected without corruption"
                )

        # Type each character literally using unicode key events
        for c in text:
            self._driver.send_unicode_char(c)

    def _verify_point_not_occluded(self, screen_x: int, screen_y: int, label: str = "Coordinate") -> None:
        pt_hwnd = self._driver.window_from_point(screen_x, screen_y)
        pt_pid = self._driver.get_window_pid(pt_hwnd)
        if pt_pid != self.identity.pid:
            raise RuntimeError(
                f"{label} ({screen_x}, {screen_y}) occluded by window {pt_hwnd} "
                f"(belongs to PID {pt_pid}, expected bound PID {self.identity.pid})"
            )

    def _act_click(self, hwnd: int, current_rect: list[int], action: dict) -> None:
        left, top = current_rect[0], current_rect[1]
        x = int(action["x"])
        y = int(action["y"])
        screen_x = left + x
        screen_y = top + y

        self._verify_point_not_occluded(screen_x, screen_y, "Click coordinate")

        button = str(action.get("button", "left")).lower()
        if button not in ("left", "right", "middle"):
            raise ValueError(f"Unsupported mouse button: {button}")

        count = int(action.get("count", 1))
        if count == 1:
            self._driver.mouse_click(button, (screen_x, screen_y))
        elif count == 2:
            self._driver.mouse_double_click(button, (screen_x, screen_y))
        else:
            raise ValueError(f"Unsupported click count: {count}")

    def _act_move(self, hwnd: int, current_rect: list[int], action: dict) -> None:
        left, top = current_rect[0], current_rect[1]
        x = int(action["x"])
        y = int(action["y"])
        screen_x = left + x
        screen_y = top + y

        self._verify_point_not_occluded(screen_x, screen_y, "Move coordinate")
        self._driver.mouse_move((screen_x, screen_y))

    def _act_scroll(self, hwnd: int, current_rect: list[int], action: dict) -> None:
        left, top = current_rect[0], current_rect[1]
        x = int(action["x"])
        y = int(action["y"])
        screen_x = left + x
        screen_y = top + y

        self._verify_point_not_occluded(screen_x, screen_y, "Scroll coordinate")
        steps = int(action.get("steps", 0))
        self._driver.mouse_scroll((screen_x, screen_y), steps)

    def _act_drag(self, hwnd: int, current_rect: list[int], action: dict) -> None:
        left, top = current_rect[0], current_rect[1]
        start_x = left + int(action["x"])
        start_y = top + int(action["y"])
        end_x = left + int(action["to_x"])
        end_y = top + int(action["to_y"])

        self._verify_point_not_occluded(start_x, start_y, "Drag start coordinate")
        self._verify_point_not_occluded(end_x, end_y, "Drag end coordinate")

        injected_down = False
        try:
            self._driver.mouse_press("left", (start_x, start_y))
            injected_down = True
            self._driver.mouse_move((end_x, end_y))
            self._driver.mouse_release("left", (end_x, end_y))
            injected_down = False
        finally:
            if injected_down:
                try:
                    self._driver.mouse_release("left", (end_x, end_y))
                except Exception:
                    pass

    def _act_key(self, hwnd: int, expected: dict, action: dict) -> None:
        raw_key = action.get("key")
        if not isinstance(raw_key, str) or not raw_key.strip():
            raise ValueError("key action requires non-empty string 'key'")

        modifier_vks, base_vk = self._parse_key_chord(raw_key.strip())

        injected_keys: list[int] = []
        try:
            for mod_vk in modifier_vks:
                injected_keys.append(mod_vk)
                self._driver.key_down(mod_vk)
            injected_keys.append(base_vk)
            self._driver.key_down(base_vk)
        finally:
            errors = []
            while injected_keys:
                key_vk = injected_keys.pop()
                try:
                    self._driver.key_up(key_vk)
                except Exception as error:
                    errors.append(str(error))
            if errors:
                raise RuntimeError("Input key cleanup failed; outcome is unknown: " + "; ".join(errors))

    def _parse_key_chord(self, key_spec: str) -> tuple[list[int], int]:
        """Parse key string or chord, strictly checking allowlist and denials."""
        tokens = [t.strip() for t in key_spec.split("+")]
        if not tokens or any(not t for t in tokens):
            raise ValueError(f"Invalid key chord specification: {key_spec}")

        upper_tokens = [t.upper() for t in tokens]
        upper_token_set = set(upper_tokens)

        # Check for denied markers (Win keys, etc.)
        for tok in upper_tokens:
            if tok in _DENIED_KEY_MARKERS or tok.startswith("WIN"):
                raise ValueError(f"Windows/Meta key chords are denied: {key_spec}")

        # Check for explicit denied chords
        if {"ALT", "TAB"}.issubset(upper_token_set):
            raise ValueError(f"Global switch chord denied: {key_spec}")
        if {"CTRL", "ESC"}.issubset(upper_token_set):
            raise ValueError(f"Global switch chord denied: {key_spec}")
        if {"ALT", "ESC"}.issubset(upper_token_set):
            raise ValueError(f"Global switch chord denied: {key_spec}")
        if {"CTRL", "ALT", "DEL"}.issubset(upper_token_set) or {"CTRL", "ALT", "DELETE"}.issubset(upper_token_set):
            raise ValueError(f"Global switch chord denied: {key_spec}")

        if len(upper_tokens) == 1:
            token = upper_tokens[0]
            if token in _ALLOWED_SPECIAL_KEYS:
                return [], _ALLOWED_SPECIAL_KEYS[token]
            if len(tokens[0]) == 1 and tokens[0].isascii() and tokens[0].isalnum():
                return [], ord(tokens[0].upper())
            raise ValueError(f"Key not in allowlist: {key_spec}")

        # Multiple tokens: all but last must be modifiers
        modifiers = upper_tokens[:-1]
        base_token = upper_tokens[-1]
        raw_base = tokens[-1]

        mod_vks: list[int] = []
        for mod in modifiers:
            if mod not in _ALLOWED_MODIFIERS:
                raise ValueError(f"Unsupported modifier '{mod}' in chord: {key_spec}")
            mod_vks.append(_ALLOWED_MODIFIERS[mod])

        # Validate base token
        base_vk: int | None = None
        if len(raw_base) == 1 and raw_base.isascii() and raw_base.isalnum():
            base_vk = ord(raw_base.upper())
        elif base_token in _ALLOWED_SPECIAL_KEYS:
            base_vk = _ALLOWED_SPECIAL_KEYS[base_token]
        else:
            raise ValueError(f"Base key '{raw_base}' in chord is not allowed: {key_spec}")

        return mod_vks, base_vk
