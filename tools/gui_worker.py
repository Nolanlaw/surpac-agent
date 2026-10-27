"""One isolated GUI request. No network listener, shell or arbitrary code payload."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tools"), str(ROOT)]
# Embedded Python deliberately omits site startup. Keep each returned DLL search
# handle alive; discarding it immediately closes the added directory again.
_dll_handles = []
if os.name == "nt":
    dlls = Path(sys.executable).parent / "Lib/site-packages/pywin32_system32"
    if dlls.is_dir():
        _dll_handles.append(os.add_dll_directory(str(dlls)))
_input_started = False


def main():
    global _input_started
    payload = json.load(sys.stdin)
    operation = payload.pop("operation")
    identity = payload.pop("identity")
    allowed = {"windows", "observe", "focus", "act"}
    if operation not in allowed:
        raise ValueError("Unsupported GUI helper operation")
    if operation in {"focus", "act"}:
        from surpac_bridge.execution_environment import require_isolated_gui
        require_isolated_gui(ROOT)
    if "image_path" in payload:
        path = Path(payload["image_path"]).resolve()
        if not path.is_relative_to(ROOT / "runs/gui"):
            raise ValueError("Screenshot destination must stay within this product's GUI evidence directory")
    from surpac_bridge.gui_windows import WindowsGuiBackend
    driver = WindowsGuiBackend(identity)
    # Serialize input from our separate harness installations without changing OS configuration.
    import win32event
    import win32api
    import win32gui
    mutex = win32event.CreateMutex(None, False, "Local\\SurpacAgent-GuiInput")
    locked = False
    try:
        wait = win32event.WaitForSingleObject(mutex, 0)
        if wait not in (win32event.WAIT_OBJECT_0, win32event.WAIT_ABANDONED):
            raise ValueError("Another Surpac GUI request owns desktop input; observe again when it finishes")
        locked = True
        if operation == "act":
            expected = payload["expected"]
            tick = expected.get("last_input_tick")
            if tick is not None and win32api.GetLastInputInfo() != tick:
                raise ValueError("Desktop input changed since this observation; observe again rather than using old coordinates")
            if list(win32gui.GetWindowRect(payload["hwnd"])) != expected["rect"]:
                raise ValueError("Window moved or resized; observe again")
            # Never enter a chord while a person may be holding a button/key.
            if any(win32api.GetAsyncKeyState(vk) & 0x8000 for vk in (1, 2, 4, 16, 17, 18)):
                raise ValueError("A mouse button or modifier is held; stop input and reobserve after it is released")
        _input_started = operation in {"act", "focus"}
        value = getattr(driver, operation)(**payload)
        if operation == "observe":
            value["last_input_tick"] = win32api.GetLastInputInfo()
        return value
    finally:
        if locked:
            win32event.ReleaseMutex(mutex)
        win32api.CloseHandle(mutex)


if __name__ == "__main__":
    try:
        value = main()
        print(json.dumps(dict(ok=True, value=value), ensure_ascii=False), flush=True)
    except Exception as error:
        # Only explicit preflight refusals are known to precede all input.
        print(json.dumps(dict(ok=False, error=f"{type(error).__name__}: {error}",
            input_may_have_happened=_input_started), ensure_ascii=False), flush=True)
