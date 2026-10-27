"""Private stdio executor. Public MCP and typed validation remain on the host.

Startup and native session dispatch need only the standard library. Image and
physical-input dependencies are loaded only for those explicit operations.
This is not a public MCP server, code runner, or alternate Surpac implementation.
"""
from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
import sys

from .execution_environment import require_isolated_gui
from .native_session_core import NativeSessionCore, public_result


CORE_TOOLS = {
    "surpac_get_object_state": "read_object", "surpac_get_session_state": "state",
    "surpac_get_command": "get_command", "surpac_pick_object": "pick",
    "surpac_preview_change": "preview", "surpac_apply_change": "apply",
    "surpac_restore_checkpoint": "restore", "surpac_save_copy": "save",
    "surpac_set_view": "view", "surpac_load_artifact": "load_artifact",
}
UI_TOOLS = {
    "surpac_ui_begin": "begin", "surpac_ui_observe": "observe",
    "surpac_ui_focus": "focus", "surpac_ui_act": "act",
    "surpac_ui_get_action": "get_action", "surpac_ui_end": "end",
}
TOOLS = set(CORE_TOOLS) | set(UI_TOOLS) | {
    "surpac_get_capabilities", "surpac_list_sessions", "surpac_open_work_copy",
    "surpac_query_geometry", "surpac_capture_view", "surpac_read_image_artifact",
}


def response(value, *, images=()):
    failed = value.get("state") in {"FAILED", "CANCELLED", "UNKNOWN_REQUIRES_RECONCILIATION"}
    value = public_result(value)
    if failed:
        value = dict(value, next="Reconcile the same command_id; do not replay an uncertain write")
    return dict(isError=failed, structuredContent=value, content=[dict(type="text",
        text=json.dumps(value, ensure_ascii=False, allow_nan=False)), *images])


def image_block(pixels):
    return dict(type="image", data=base64.b64encode(pixels).decode("ascii"), mimeType="image/png")


class GuestWorker:
    def __init__(self, root: Path):
        self.root = Path(root).resolve()
        self.sessions = NativeSessionCore(self.root)
        self.boundary = lambda: require_isolated_gui(self.root)
        self.gui = None

    def call(self, name, arguments):
        if name not in TOOLS:
            raise ValueError("Unsupported guest operation; use the host-native route for the other advertised tools")
        boundary = self.boundary()
        data = arguments.get("params", {})
        if name == "surpac_get_capabilities":
            return response(dict(protocol="surpac-guest-rpc/v1", execution_boundary=boundary,
                scope="Existing native session backend and isolated GUI only", tools=sorted(TOOLS)))
        if name == "surpac_list_sessions":
            return response(self.sessions.list_sessions())
        if name == "surpac_open_work_copy":
            return response(self.sessions.open_work_copy(data["run_id"], data["artifact"]))
        if name in CORE_TOOLS:
            return response(self.sessions.perform_core(CORE_TOOLS[name], data))
        if name == "surpac_query_geometry":
            from .geometry_query import query_session_geometry
            return response(query_session_geometry(data, self.sessions))
        if name in {"surpac_capture_view", "surpac_read_image_artifact"}:
            from .image_artifacts import read_png_transport
            if name == "surpac_capture_view":
                value = self.sessions.get(data["session_id"]).capture_view(data["command_id"])
                if value.get("state") != "SUCCEEDED":
                    return response(value)
                metadata = value["image"]
                value = {key: value[key] for key in ("command_id", "session_id", "state", "recorded_at",
                    "viewport", "observation_scope", "geometry_modified") if key in value}
            else:
                metadata = dict(artifact=data["artifact"], sha256=data["expected_sha256"])
                value = dict(scope="SELECTED_IMAGE_ARTIFACT")
            confirmed, pixels = read_png_transport(self.root, metadata["artifact"], metadata["sha256"])
            return response(dict(value, image=confirmed), images=[image_block(pixels)])
        if self.gui is None:
            from .gui_control import GuiService
            self.gui = GuiService(self.root)
        value = getattr(self.gui, UI_TOOLS[name])(**data)
        observation = value.get("observation", value)
        images = []
        if not value.get("replayed") and observation.get("image"):
            metadata = observation["image"]
            path = (self.root / metadata["path"]).resolve()
            if not path.is_relative_to(self.root / "runs/gui"):
                raise ValueError("Screenshot artifact escaped GUI evidence directory")
            pixels = path.read_bytes()
            if hashlib.sha256(pixels).hexdigest() != metadata["sha256"]:
                raise ValueError("GUI screenshot changed after its observation; observe again")
            images.append(image_block(pixels))
        return response(value, images=images)


def _object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("Duplicate JSON key")
        value[key] = item
    return value


def _nonfinite(value):
    raise ValueError("Non-finite JSON number")


def serve(handler, source=None, destination=None):
    """One ordered request at a time. EOF exits; writes are never auto-replayed."""
    source, destination = source or sys.stdin, destination or sys.stdout
    limit = 8 * 1024 * 1024
    while line := source.readline(limit + 1):
        request_id = None
        try:
            if len(line) > limit:
                raise ValueError("Request too large")
            request = json.loads(line, object_pairs_hook=_object, parse_constant=_nonfinite)
            if (not isinstance(request, dict) or set(request) != {"jsonrpc", "id", "method", "params"}
                    or request["jsonrpc"] != "2.0" or type(request["id"]) not in {int, str}):
                raise ValueError("Invalid private RPC request")
            request_id = request["id"]
            params = request["params"]
            if (request["method"] != "surpac/call" or not isinstance(params, dict)
                    or set(params) != {"name", "arguments"} or not isinstance(params["name"], str)
                    or not isinstance(params["arguments"], dict)):
                raise ValueError("Expected a named Surpac tool with object arguments")
        except (ValueError, TypeError) as error:
            returned = dict(error=dict(code=-32600, message=str(error)))
        else:
            try:
                returned = dict(result=handler(params["name"], params["arguments"]))
            except Exception as error:
                # A native effect may have occurred. Keep its IDs and receipts;
                # do not label an arbitrary backend exception NOT_SUBMITTED.
                value = dict(reason=str(error), error_type=type(error).__name__,
                    next="Inspect original run/command IDs before retrying")
                returned = dict(result=dict(response(value), isError=True))
        destination.write(json.dumps(dict(jsonrpc="2.0", id=request_id, **returned),
            ensure_ascii=False, allow_nan=False) + "\n")
        destination.flush()
        if len(line) > limit:
            break
