"""Native session operations shared by host tools and the isolated executor.

Only the standard library and existing native backend are imported here. Public
MCP schemas stay in the host process; this module never accepts source code.
"""
from __future__ import annotations

from dataclasses import asdict
import hashlib
import json
from pathlib import Path

from .datasets import write_json
from .native import identifier
from .session import SessionIdentity, NativeSessionClient, discover_sessions, inspect_listener_security
from .session_commands import SessionCommands, dispatcher_invoker, read_native_string, verify_geometry


def public_result(value):
    """Bound tool replies; the full geometry remains in native receipts."""
    if isinstance(value, dict):
        return {k: ({"point_count": len(v), "sample": v[:5]} if k == "geometry" and isinstance(v, list)
                    else public_result(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [public_result(v) for v in value]
    return value


def _listener_security(identity):
    try:
        return inspect_listener_security(identity.port, identity.pid)
    except OSError:
        return dict(status='LISTENER_INSPECTION_UNAVAILABLE', port=identity.port, expected_pid=identity.pid)


class NativeSessionCore:
    def __init__(self, project: Path):
        self.project = Path(project).resolve()
        self.sessions = {}

    def list_sessions(self):
        return {"sessions": [{"pid": v.pid, "start_time": str(v.start_time), "version": v.version,
            "session_id": "sp-" + hashlib.sha256(v.session_id.encode()).hexdigest()[:24],
            "listener_security": _listener_security(v),
            "connected": (self.project / "runs/surpac-session" / ("sp-" + hashlib.sha256(v.session_id.encode()).hexdigest()[:24]) / "binding.json").exists()}
            for v in discover_sessions()], "scope": "Surpac 2020 local sessions; an explicit PID is required"}

    def open_work_copy(self, run_id, artifact, *, java_accessibility=False):
        from start_companion_session import start
        binding = start(run_id, artifact, java_accessibility=java_accessibility)
        connected = self.connect(binding["identity"]["pid"])
        state = self.get(connected["session_id"]).object_state("sp_companion_base")
        original = self.project / artifact
        if hashlib.sha256(original.read_bytes()).hexdigest() != binding['source_sha256']:
            raise ValueError('Source changed after native launch; preserve this owned session and reconcile it')
        initial_checks = verify_geometry(read_native_string(original), state['geometry'])
        input_name = binding.get("working_input_name", "interpretation.str")
        if input_name not in {"input1.str", "interpretation.str"}:
            raise ValueError("Unrecognized native working-input identity; reconcile the launch")
        input_artifact = (Path(binding["cwd"]) / input_name).relative_to(self.project).as_posix()
        return dict(connected, loaded=state, source_artifact=binding["source_artifact"],
                    working_input_name=input_name, working_input_artifact=input_artifact,
                    native_file_input=(dict(location="input", id=1, artifact=input_artifact,
                                            source_sha256=binding["source_sha256"])
                                       if input_name == "input1.str" else None),
                    owned_work_directory=str(Path(binding["cwd"]).resolve()),
                    source_sha256=binding["source_sha256"], source_point_count=binding["source_point_count"],
                    source_preserved=binding["source_preserved"], initial_native_copy_checks=initial_checks,
                    native_window_layout=binding.get("native_window_layout"),
                    reused_live_session=binding.get("reused_live_session", False))

    def connect(self, pid):
        matches = [v for v in discover_sessions() if v.pid == pid]
        if len(matches) != 1:
            raise ValueError("The explicit native PID is no longer uniquely available")
        identity = matches[0]
        alias = "sp-" + hashlib.sha256(identity.session_id.encode()).hexdigest()[:24]
        manager = SessionCommands(self.project, alias,
            dispatcher_invoker(NativeSessionClient(identity, timeout=900), self.project))
        state = manager.session_state()
        cwd = Path(state.get("cwd", "")).resolve()
        if not cwd.is_relative_to(self.project):
            raise ValueError("Native working directory is outside this project; no binding was saved")
        binding = {"session_id": alias, "identity": asdict(identity), "cwd": str(cwd),
                   "owned": False, "scope": "project copy; new candidate objects only"}
        path = manager.directory / "binding.json"
        if path.exists():
            previous = json.loads(path.read_text(encoding="utf-8"))
            if previous["identity"]["session_id"] != identity.session_id:
                raise ValueError("Binding identity changed")
            binding["owned"] = previous.get("owned", False)
        write_json(path, binding)
        self.sessions[alias] = manager
        return {"session_id": alias, "pid": pid, "start_time": str(identity.start_time),
                "version": identity.version, "native": state, "listener_security": _listener_security(identity),
                "limits": ["Original layers are retained; user mouse edits are not locked",
                           "Point selection requires native function-centric/Orbit mode"]}

    def get(self, session_id):
        session_id = identifier(session_id)
        if session_id not in self.sessions:
            path = self.project / "runs/surpac-session" / session_id / "binding.json"
            if not path.resolve().is_relative_to(self.project):
                raise ValueError("Binding path escapes project")
            binding = json.loads(path.read_text(encoding="utf-8"))
            if binding["session_id"] != session_id or not Path(binding["cwd"]).resolve().is_relative_to(self.project):
                raise ValueError("Binding belongs to another project")
            self.sessions[session_id] = SessionCommands(self.project, session_id,
                dispatcher_invoker(NativeSessionClient(SessionIdentity(**binding["identity"]), timeout=900), self.project))
        return self.sessions[session_id]

    def perform_core(self, action, data):
        if action not in {"read_object", "state", "get_command", "pick", "preview", "apply",
                          "restore", "save", "view", "load_artifact"}:
            raise ValueError("Unsupported native session operation")
        manager = self.get(data["session_id"])
        if action == "read_object":
            return manager.object_state(data["layer"])
        if action == "state":
            return manager.session_state()
        if action == "get_command":
            return manager.get_command(data["command_id"])
        if action == "pick":
            return manager.start_pick(data["command_id"])
        if action == "preview":
            change = dict(data["change"])
            operation = change.pop("operation")
            return manager.preview(data["command_id"], data["target"], operation, **change)
        if action == "apply":
            return manager.apply(data["command_id"], data["preview_id"])
        if action == "restore":
            return manager.restore(data["command_id"], data["checkpoint_id"])
        if action == "save":
            return manager.save_copy(data["command_id"], data["target"])
        if action == "view":
            args = {k: v for k, v in data.items()
                    if v is not None and k not in {"session_id", "command_id", "action"}}
            preset = args.pop("preset", "get")
            if not args.get("make_active"):
                args.pop("make_active", None)
            if data["action"] == "camera":
                if set(args) - {"operation", "camera_position", "target_position", "up_vector", "projection", "rotation_degrees"}:
                    raise ValueError("Camera actions do not accept layer or display parameters")
                args["operation"] = preset
                for public, prefix in (("camera_position", "camera"), ("target_position", "target"), ("up_vector", "up")):
                    if public in args:
                        for axis, value in zip("xyz", args.pop(public)):
                            args[prefix + "_" + axis] = value
                if "rotation_degrees" in args:
                    args["rotationincrement"] = args.pop("rotation_degrees")
            elif not data.get("layer"):
                raise ValueError("Display actions require an explicit layer")
            return manager.view(data["command_id"], data["action"], **args)
        relative = Path(data["artifact"])
        if (relative.is_absolute() or not relative.parts or ".." in relative.parts
                or relative.parts[0] not in {"runs", "deliverables"}
                or relative.suffix.lower() not in {".str", ".dtm"}):
            raise ValueError("Only registered project run/deliverable STR copies can be loaded")
        if relative.suffix.lower() == ".dtm":
            return manager.load_mesh_copy(data["command_id"], self.project / relative)
        return manager.load_copy(data["command_id"], self.project / relative)
