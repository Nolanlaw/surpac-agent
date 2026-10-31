"""Persistent observe/act protocol for a project-bound native Surpac window.

The GUI lease coordinates our tools; it is not an OS or filesystem sandbox.
Action receipts prove input delivery only. Native artifacts need separate checks.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4

from .native_lock import acquire_native_lock, release_native_lock
from .execution_environment import require_isolated_gui


def write_json(path: Path, value: dict) -> None:
    temporary = path.with_name(".j-" + uuid4().hex[:12])
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf8")
    try:
        for attempt in range(5):
            try:
                temporary.replace(path)
                return
            except PermissionError:
                # Windows readers/scanners can briefly deny atomic replace.
                # Retry the same completed bytes, never the native input.
                if os.name != "nt" or attempt == 4:
                    raise
                time.sleep(0.02 * (attempt + 1))
    finally:
        temporary.unlink(missing_ok=True)


class GuiService:
    def __init__(self, root: Path, runner=None, clock=time.time, environment_check=None):
        self.root = Path(root).resolve()
        self.runner = runner or self._run_helper
        self.clock = clock
        self.environment_check = environment_check or (lambda: require_isolated_gui(self.root))

    def _directory(self, session_id: str) -> Path:
        if not session_id or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_" for c in session_id):
            raise ValueError("Use an exact session_id returned by Surpac tools")
        path = self.root / "runs/gui" / session_id
        if not path.resolve().is_relative_to(self.root / "runs/gui"):
            raise ValueError("GUI state path escapes this installation")
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _binding(self, session_id: str) -> dict:
        self._directory(session_id)
        path = self.root / "runs/surpac-session" / session_id / "binding.json"
        if not path.resolve().is_relative_to(self.root):
            raise ValueError("Session binding escapes project")
        value = json.loads(path.read_text(encoding="utf8"))
        cwd = Path(value["cwd"]).resolve()
        if value["session_id"] != session_id or not cwd.is_relative_to(self.root):
            raise ValueError("Session is not bound to this project")
        launch = json.loads((cwd / "owned_launch.json").read_text(encoding="utf8"))
        if not launch.get("owned") or launch["pid"] != value["identity"]["pid"]:
            raise ValueError("Open an owned work copy first; original/manual windows are not GUI write targets")
        return value

    @contextmanager
    def _serial(self, session_id):
        path = self._directory(session_id) / ".operation.lock"
        try:
            with path.open("x", encoding="utf8") as stream:
                stream.write(str(__import__("os").getpid()))
        except FileExistsError as error:
            raise ValueError("CONTROL_CHANNEL_BUSY: this session's control channel is reserved; "
                "no new operation was started. Let pending requests finish or reconcile their receipts "
                "before retrying. Do not remove the reservation") from error
        try:
            yield
        finally:
            path.unlink(missing_ok=True)

    def _run_helper(self, payload: dict) -> dict:
        completed = subprocess.run(
            [sys.executable, "-X", "utf8", "-B", str(self.root / "tools/gui_worker.py")],
            input=json.dumps(payload, ensure_ascii=False), text=True, encoding="utf8",
            capture_output=True, timeout=25, cwd=self.root,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if completed.returncode:
            raise RuntimeError("GUI helper failed: " + completed.stderr[-1200:])
        result = json.loads(completed.stdout)
        if not result.get("ok"):
            if result.get("input_may_have_happened"):
                raise RuntimeError(result.get("error", "GUI input outcome is unknown"))
            raise ValueError(result.get("error", "GUI request refused before input"))
        return result["value"]

    def _call(self, session_id: str, operation: str, **arguments) -> dict:
        binding = self._binding(session_id)
        return self.runner(dict(operation=operation, identity=binding["identity"], **arguments))

    def _lease(self, session_id: str) -> dict:
        path = self._directory(session_id) / "lease.json"
        message = "No active control lease. Use surpac_controls_begin for native Java or surpac_ui_begin for isolated GUI; never edit lock files"
        try:
            lease = json.loads(path.read_text(encoding="utf8"))
            lock = json.loads((self.root / "runs/.native.lock").read_text(encoding="utf8"))
        except FileNotFoundError:
            raise ValueError(message) from None
        if lease["state"] != "ACTIVE" or lock.get("run_id") != lease["run_id"] or lock.get("token") != lease["token"]:
            raise ValueError(message)
        return lease

    def begin(self, session_id: str) -> dict:
        desktop_usage = self.environment_check()
        with self._serial(session_id):
            self._binding(session_id)
            windows = self._call(session_id, "windows")
            previous_path = self._directory(session_id) / "lease.json"
            if previous_path.exists():
                previous = json.loads(previous_path.read_text(encoding="utf8"))
                if previous["state"] == "ACTIVE":
                    self._lease(session_id)
                    return dict(session_id=session_id, windows=windows, reused=True, state="ACTIVE", desktop_usage=desktop_usage)
            owner = dict(run_id="gui-" + uuid4().hex[:20], token=uuid4().hex, session_id=session_id)
            acquire_native_lock(self.root, owner)
            try:
                write_json(previous_path, dict(owner, state="ACTIVE", started_at=self.clock()))
            except Exception:
                release_native_lock(self.root, owner["run_id"], owner["token"])
                raise
            return dict(session_id=session_id, windows=windows, state="ACTIVE", reused=False,
                desktop_usage=desktop_usage,
                next_action="Choose a returned window and call surpac_ui_focus, then observe/act one action at a time",
                limits="Our native tools are paused by this lease. Human and other desktop input are not locked. GUI is not a filesystem sandbox.")

    def _observe(self, session_id: str, window_id: int | None) -> dict:
        desktop_usage = self.environment_check()
        windows = self._call(session_id, "windows")
        if not windows:
            return dict(session_id=session_id, state="NO_VISIBLE_WINDOWS", windows=[], next_action="Check whether this owned process exited; end its GUI lease without relaunching")
        if window_id is None:
            # Swing menus are separate top-level windows and are not painted
            # into the parent HWND's bitmap. EnumWindows is front-to-back.
            # Observe the front popup when this process owns the foreground;
            # the model must still read its actual image before choosing input.
            popups = [w for w in windows if w.get("enabled") and w.get("class_name") in {"SunAwtWindow", "#32768"}]
            selected = [w for w in windows if w.get("foreground")]
            if selected and popups:
                selected = popups[:1]
            if len(selected) != 1:
                selected = [w for w in windows if w.get("enabled")]
            if len(selected) != 1:
                raise ValueError("Choose one exact window_id from the returned Surpac windows")
            window_id = selected[0]["hwnd"]
        if window_id not in {w["hwnd"] for w in windows}:
            raise ValueError("Window is not a currently visible member of this Surpac process")
        directory = self._directory(session_id) / "observations"
        directory.mkdir(exist_ok=True)
        token = uuid4().hex
        image = directory / (token + ".png")
        state = self._call(session_id, "observe", hwnd=window_id, image_path=str(image))
        if not image.is_file():
            raise ValueError("Screenshot missing; no actionable observation issued")
        # The same image pixels seen by the model define all coordinate actions.
        from PIL import Image
        with Image.open(image) as bitmap:
            original_size = bitmap.size
            if bitmap.width > 1600 or bitmap.height > 1200:
                bitmap.thumbnail((1600, 1200))
                bitmap.save(image, format="PNG")
            size = bitmap.size
        observation = dict(session_id=session_id, observation_id=token, observed_at=self.clock(),
            expires_after_seconds=120, consumed=False, window=state["window"], controls=state.get("controls", []),
            windows=windows, image=dict(path=image.relative_to(self.root).as_posix(), width=size[0], height=size[1],
                original_width=original_size[0], original_height=original_size[1], sha256=hashlib.sha256(image.read_bytes()).hexdigest()),
            last_input_tick=state.get("last_input_tick"), capture=state.get("capture", "window"),
            desktop_usage=desktop_usage,
            limits=state.get("limits", []))
        observation["image"]["screen_rect"] = state.get("image_screen_rect", state["window"]["rect"])
        write_json(directory / (token + ".json"), observation)
        return observation

    def observe(self, session_id: str, window_id: int | None = None) -> dict:
        with self._serial(session_id):
            self._lease(session_id)
            return self._observe(session_id, window_id)

    def focus(self, session_id: str, window_id: int) -> dict:
        self.environment_check()
        with self._serial(session_id):
            self._lease(session_id)
            self._call(session_id, "focus", hwnd=window_id)
            return self._observe(session_id, window_id)

    def _observation(self, session_id, token, *, usable=True):
        if len(token) != 32 or any(c not in "0123456789abcdef" for c in token):
            raise ValueError("Use an exact observation_id returned by surpac_ui_observe")
        path = self._directory(session_id) / "observations" / (token + ".json")
        value = json.loads(path.read_text(encoding="utf8"))
        if usable and (value["consumed"] or self.clock() - value["observed_at"] > 120):
            raise ValueError("Observation was consumed or expired. Observe again before choosing an action")
        return path, value

    def act(self, session_id: str, observation_id: str, command_id: str, action: dict) -> dict:
        desktop_usage = self.environment_check()
        if not command_id or len(command_id) > 64 or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_" for c in command_id):
            raise ValueError("Use a short new command_id for each intended input")
        with self._serial(session_id):
            self._lease(session_id)
            actions = self._directory(session_id) / "actions"
            actions.mkdir(exist_ok=True)
            path = actions / (command_id + ".json")
            intent = dict(observation_id=observation_id, action=action)
            if path.exists():
                previous = json.loads(path.read_text(encoding="utf8"))
                if previous["intent"] != intent:
                    raise ValueError("Command ID already belongs to a different action")
                return dict(previous, replayed=True, next_action="This is an archived input receipt, not a new screenshot. Observe current state; do not resend")
            opath, observation = self._observation(session_id, observation_id)
            if observation["desktop_usage"]["worker_epoch"] != desktop_usage["worker_epoch"]:
                raise ValueError("Worker generation changed; rediscover native targets and observe again")
            translated = dict(action)
            width, height = observation["image"]["width"], observation["image"]["height"]
            rect = observation["window"]["rect"]
            capture = observation["image"].get("screen_rect", rect)
            for xkey, ykey in (("x", "y"), ("to_x", "to_y")):
                if xkey in translated:
                    x, y = translated[xkey], translated[ykey]
                    if not (0 <= x < width and 0 <= y < height):
                        raise ValueError("Coordinates must refer to the exact returned screenshot, within its pixel bounds")
                    translated[xkey] = capture[0] - rect[0] + int(x * (capture[2] - capture[0]) / width)
                    translated[ykey] = capture[1] - rect[1] + int(y * (capture[3] - capture[1]) / height)
            observation["consumed"] = True
            write_json(opath, observation)
            record = dict(session_id=session_id, command_id=command_id, intent=intent, state="INPUT_PENDING", recorded_at=self.clock())
            write_json(path, record)
            try:
                result = self._call(session_id, "act", hwnd=observation["window"]["hwnd"],
                    expected=dict(observation["window"], last_input_tick=observation.get("last_input_tick")), action=translated)
                record.update(state="INPUT_SENT", input=result)
            except ValueError as error:
                record.update(state="REFUSED_BEFORE_INPUT", error=str(error))
            except Exception as error:
                record.update(state="OUTCOME_UNKNOWN", error=f"{type(error).__name__}: {error}")
            write_json(path, record)
            if record["state"] == "INPUT_SENT":
                try:
                    record["observation"] = self._observe(session_id, None)
                except Exception as error:
                    record["observation_error"] = str(error)
                    record["next_action"] = "Input was sent; reobserve current windows before any further input. Do not resend"
                write_json(path, record)
            return record

    def get_action(self, session_id: str, command_id: str) -> dict:
        if not command_id or len(command_id) > 64 or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_" for c in command_id):
            raise ValueError("Invalid command_id")
        return json.loads((self._directory(session_id) / "actions" / (command_id + ".json")).read_text(encoding="utf8"))

    def end(self, session_id: str, observation_id: str | None = None) -> dict:
        with self._serial(session_id):
            lease = self._lease(session_id)
            if observation_id:
                self._observation(session_id, observation_id)
            else:
                from .session import _process_identity
                binding = self._binding(session_id)
                identity = binding["identity"]
                actual = _process_identity(identity["pid"])
                if actual is not None:
                    if len(actual) != 3 or not {"start_time", "executable"} <= identity.keys():
                        raise ValueError("Process generation is not verified; preserve its control lease")
                    if (actual[0] == identity["pid"] and actual[1] == identity["start_time"]
                            and os.path.normcase(os.path.realpath(actual[2])) == os.path.normcase(os.path.realpath(identity["executable"]))):
                        raise ValueError("Observe the final idle UI first, then call surpac_controls_end with that returned observation_id; omit it only after this exact owned process has exited")
            # Releasing a coordination lease does not cancel a native form/function.
            if not release_native_lock(self.root, lease["run_id"], lease["token"]):
                raise ValueError("GUI lock owner changed; do not remove another owner's lock")
            write_json(self._directory(session_id) / "lease.json", dict(lease, state="ENDED", ended_at=self.clock()))
            return dict(session_id=session_id, state="ENDED", native_objects_require_fresh_readback=True,
                next_action="Read native objects/digests and verify saved files. Old previews and screenshots are not current. This does not certify geological correctness.")
