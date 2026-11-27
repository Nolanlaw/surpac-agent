"""Surpac Agent: native host tools first, optional isolated GUI tools."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "src"), str(ROOT)]

from mcp.server.fastmcp import FastMCP, Image
from mcp.types import CallToolResult, TextContent, Tool, ToolAnnotations
from surpac_bridge import PRODUCT_VERSION
from surpac_bridge.sqlite_guard import sqlite_wal_safety_report
import product_mcp_server as native
from isolated_mcp import ControllerMCP, forwarded_tool, result

# Separate tool names preserve execution context without rewriting session IDs,
# hidden alias registries, or silently migrating a live native session.
GUI_CONTINUATIONS = {
    "surpac_gui_stage_inputs": "surpac_stage_inputs",
    "surpac_gui_open_work_copy": "surpac_open_work_copy",
    "surpac_gui_list_sessions": "surpac_list_sessions",
    "surpac_gui_get_session_state": "surpac_get_session_state",
    "surpac_gui_get_object_state": "surpac_get_object_state",
    "surpac_gui_query_geometry": "surpac_query_geometry",
    "surpac_gui_capture_view": "surpac_capture_view",
    "surpac_gui_read_image_artifact": "surpac_read_image_artifact",
    "surpac_gui_get_command": "surpac_get_command",
    "surpac_gui_preview_change": "surpac_preview_change",
    "surpac_gui_apply_change": "surpac_apply_change",
    "surpac_gui_save_copy": "surpac_save_copy",
    "surpac_gui_restore_checkpoint": "surpac_restore_checkpoint",
    "surpac_gui_load_artifact": "surpac_load_artifact",
    "surpac_gui_set_view": "surpac_set_view",
    "surpac_gui_pick_object": "surpac_pick_object",
}
GUI_INPUT = {"surpac_ui_begin", "surpac_ui_observe", "surpac_ui_focus",
             "surpac_ui_act", "surpac_ui_get_action", "surpac_ui_end"}
HOST_EXCLUDED = GUI_INPUT | {"surpac_pick_object"}

# Some harnesses repeat server instructions beside every tool. Keep the shared
# preamble short; the complete workflow remains available once, on demand.
BRIEF_INSTRUCTIONS = (
    "Operate Surpac2020 from the existing Agent chat; no panel is required. "
    "First read surpac_get_capabilities and surpac_get_workflow. Discover exact schemas "
    "with surpac_describe_tool and unfamiliar native operations through installed official help "
    "and surpac_function_catalog. Use native host copies first; never send host mouse/keyboard "
    "input or force foreground. Physical input is isolated-GUI only and Sandbox is optional. "
    "Keep native and guest session/artifact roots separate. Preserve originals and global "
    "configuration. Use fresh object digests, exact preview/apply, save and native reopen. "
    "Reconcile the original ID after an unknown write; never blindly repeat it. "
    "Never edit coordination files; reconcile launches with controls_get_launch and end owned leases through controls_end. "
    "View actual pixels with surpac_capture_view or surpac_read_image_artifact. Keep missing geological, "
    "unit, assay, QAQC and density data unknown. Verify saved outputs; execution is not "
    "professional geological approval. Reuse unchanged accepted results."
)


def normalize(raw):
    if isinstance(raw, CallToolResult):
        return raw
    structured = None
    if isinstance(raw, tuple):
        raw, structured = raw
    if isinstance(raw, dict):
        return result(raw)
    content = [raw] if isinstance(raw, (str, Image)) else list(raw)
    content = [part.to_image_content() if isinstance(part, Image)
               else TextContent(type='text', text=part) if isinstance(part, str)
               else part for part in content]
    return CallToolResult(content=content, structuredContent=structured)


class AgentMCP(FastMCP):
    def __init__(self, root=ROOT, catalog=native, gui=None):
        self.root, self.catalog = root, catalog
        self.gui = gui or ControllerMCP(root, native_catalog=catalog)

        @asynccontextmanager
        async def lifespan(server):
            try:
                yield {}
            finally:
                await self.gui.connection.close()

        self.workflow_guidance = catalog.INSTRUCTIONS + "\n" + (
            "Execution routing: ordinary native tools run locally on this installation's work copies. "
            "Sandbox is OPTIONAL and is not a prerequisite for native data checks, modelling, estimation, editing or reports. "
            "Never use host mouse/keyboard, foreground forcing, or human picking. "
            "surpac_controls_* reads and operates supported Java accessible controls on owned native private-desktop copies without physical input; it is a native route, not a guest alias. surpac_scl_call composes installed documented APIs; function_open common native coordinate tables support picks/drags after correct viewport framing, without host input. "
            "surpac_ui_* and surpac_gui_* run only in the explicitly prepared isolated environment. "
            "The two environments have distinct sessions and artifact roots. Do not pass a native-host session ID to a GUI tool. "
            "If GUI is needed, save a native STR copy, stage that exact saved path with surpac_gui_stage_inputs, "
            "then surpac_gui_open_work_copy and continue only with its returned guest session ID. "
            "Use surpac_gui_get_object_state and surpac_gui_save_copy after GUI edits to verify persistence. "
            "Missing GUI setup must not prevent unrelated native work, start Sandbox, request host input, or replay an unknown write. "
            "Do not claim all Surpac functions or geological judgments have been validated. "
            "If a tool schema is not visible, call surpac_describe_tool with its exact name before constructing arguments. "
            "Do not probe writing tools with empty/guessed requests or fall back to reading source/host logs.")
        super().__init__("surpac_agent", lifespan=lifespan, instructions=BRIEF_INSTRUCTIONS)

        @self.resource("surpac://workflow", mime_type="text/markdown")
        def workflow():
            return self.workflow_guidance

    async def list_tools(self):
        original = {t.name: t for t in await self.catalog.mcp.list_tools()}
        listed = [t for name, t in original.items() if name not in HOST_EXCLUDED]
        for name in sorted(GUI_INPUT):
            if name in original:
                tool = forwarded_tool(original[name])
                tool.description = "ISOLATED GUI ONLY. Use the guest session returned by surpac_gui_open_work_copy. " + (tool.description or "")
                listed.append(tool)
        for alias, name in GUI_CONTINUATIONS.items():
            if name in original:
                tool = forwarded_tool(original[name])
                tool.name = alias
                tool.description = "ISOLATED GUI WORKSPACE ONLY; host-native sessions are not transferable. " + (tool.description or "")
                listed.append(tool)
        listed.append(Tool(name="surpac_get_execution_status",
            description="Inspect native-host availability without requiring, starting or reconnecting Sandbox. Set inspect_gui=true only to inspect optional isolated GUI readiness.",
            inputSchema={"type": "object", "properties": {"inspect_gui": {"type": "boolean", "default": False}}, "additionalProperties": False},
            annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)))
        listed.append(Tool(name="surpac_describe_tool",
            description="Read the exact current public tool description and JSON input schema without executing it. Call this when the harness hides schemas, before guessing arguments or probing a writing tool. Example: name=surpac_controls_act. No shell, files or application actions.",
            inputSchema={"type": "object", "properties": {"name": {"type": "string", "minLength": 1, "maxLength": 100}}, "required": ["name"], "additionalProperties": False},
            annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)))
        listed.append(Tool(name="surpac_get_workflow",
            description="Read the complete installed Surpac operating workflow once, including native/guest routing, scientific data limits, exact schemas, official help and safe save/recovery. No application or configuration changes.",
            inputSchema={"type": "object", "properties": {}, "additionalProperties": False},
            annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)))
        return listed

    def status(self):
        return dict(schema="surpac-execution-routing/v1", version=PRODUCT_VERSION, mode="native_first",
            sqlite_runtime=sqlite_wal_safety_report(),
            native_host=dict(state="AVAILABLE_WITHOUT_SANDBOX", root=str(self.root),
                native_tool_prefix="surpac_", data_tool_prefix="intake_", licence_and_modules="REQUIRE_NATIVE_VERIFICATION"),
            semantic_controls=dict(tool_prefix="surpac_controls_", physical_input=False, sandbox_required=False,
                requires="New owned private-desktop child with process-only Java accessibility; custom canvas coverage is not guaranteed"),
            native_forms=dict(tool_prefix="surpac_function_", discovery="installed native command/alias registries and optional saved form fields",
                execution="asynchronous native function plus observed Java controls; copied work directory only"),
            native_api=dict(tool='surpac_scl_call',physical_input=False,sandbox_required=False,
                execution='SHA-bound installed SCL documentation -> data-only calls with per-program native object refs -> partial receipts -> native save/reopen'),
            native_graphical_tables=dict(physical_input=False,sandbox_required=False,
                kinds=['select_point','digitise_point','world_drag','window_drag','select_triangle'],
                requires='Fresh native target; active working layer and actual viewport framing; requested result and saved-file verification'),
            geometry_addressing=dict(tool="surpac_query_geometry", physical_input=False,
                execution="fresh native String geometry -> identity/proximity/bounds/description query -> digest-bound edit target"),
            viewport_editing=dict(tool="surpac_query_view_vertices", physical_input=False, sandbox_required=False,
                execution="object-bound native capture -> screen-space vertex candidates -> constrained native preview -> apply -> saved-file reopen",
                preview_operation="drag_point_in_view"),
            mesh_addressing=dict(tools=["surpac_trace_mesh_ray", "surpac_trace_mesh_pixel"], physical_input=False,
                execution="inspected native triangle snapshot and optional orthographic viewport snapshot; no GUI selection"),
            native_vision=dict(tool="surpac_capture_view", physical_input=False, sandbox_required=False,
                source="Surpac2020 GIF DUMP native PNG; exact pixels/SHA, camera and viewport-plane framing"),
            isolated_gui=dict(optional=True, configured=(self.root / "executor.local.json").is_file(),
                tool_prefixes=["surpac_gui_", "surpac_ui_"], inspection_performed=False),
            sandbox_required_for_native=False, host_mouse_keyboard_input_enabled=False,
            globals_modified=False, independent_contexts=True)

    async def native_call(self, name, arguments):
        # Keep the backend's real dict/image result before FastMCP serializes it
        # to text. Argument validation still runs in its normal tool manager.
        return normalize(await self.catalog.mcp._tool_manager.call_tool(
            name, arguments, context=self.catalog.mcp.get_context(), convert_result=False))

    async def call_tool(self, name, arguments):
        arguments = arguments or {}
        if name == "surpac_get_workflow":
            if arguments:
                return result(dict(state="NOT_SUBMITTED", reason="This read-only workflow tool takes no arguments"), error=True)
            return result(dict(instructions=self.workflow_guidance, resource="surpac://workflow"))
        if name == "surpac_describe_tool":
            if set(arguments) != {"name"} or not isinstance(arguments["name"], str) or not 1 <= len(arguments["name"]) <= 100:
                return result(dict(state="NOT_SUBMITTED", reason="Use exactly name:string for one advertised tool"), error=True)
            selected = [tool for tool in await self.list_tools() if tool.name == arguments["name"]]
            if len(selected) != 1:
                return result(dict(state="NOT_FOUND", reason="Use an exact advertised tool name"), error=True)
            return result(selected[0].model_dump(mode="json", exclude_none=True))
        if name == "surpac_get_execution_status":
            if set(arguments) - {"inspect_gui"} or ("inspect_gui" in arguments and not isinstance(arguments["inspect_gui"], bool)):
                return result(dict(state="NOT_SUBMITTED", reason="Only inspect_gui:boolean is accepted"), error=True)
            status = self.status()
            if arguments.get("inspect_gui"):
                inspected = await self.gui.call_tool(name, {})
                status["isolated_gui"]["inspection"] = inspected.structuredContent
                status["isolated_gui"]["inspection_performed"] = True
            return result(status)
        if name == "surpac_pick_object":
            return result(dict(state="NOT_SUBMITTED", reason="Native picking waits for a mouse click and is disabled on the host. Use surpac_gui_pick_object on an explicitly opened guest copy; ordinary native tools remain available."), error=True)
        if name in GUI_INPUT or name in GUI_CONTINUATIONS:
            return await self.gui.call_tool(GUI_CONTINUATIONS.get(name, name), arguments)
        if name in HOST_EXCLUDED or self.catalog.mcp._tool_manager.get_tool(name) is None:
            return result(dict(state="NOT_SUBMITTED", reason="Unknown native tool; inspect the advertised schema"), error=True)
        if name == "surpac_get_capabilities":
            raw = await self.native_call(name, arguments)
            if raw.isError:
                return raw
            data = dict(raw.structuredContent or {})
            data.update(version=PRODUCT_VERSION, execution=self.status(), tool_count=len(await self.list_tools()),
                workflow=dict(tool="surpac_get_workflow", resource="surpac://workflow"),
                default_execution="native_host", gui_execution="optional_isolated_worker",
                artifact_roots=dict(native=str(self.root / "runs"), gui=str(self.root / "isolated" / "worker" / "runs")))
            return result(data)
        return await self.native_call(name, arguments)


mcp = AgentMCP()

if __name__ == "__main__":
    mcp.run(transport="stdio")
