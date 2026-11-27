"""Surpac Agent with deployment-time tool profiles and stateless transports."""
from __future__ import annotations

import argparse
import asyncio
from contextlib import asynccontextmanager
from functools import cache
from importlib import import_module
from ipaddress import ip_address
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "src"), str(ROOT)]

from mcp.server.fastmcp import FastMCP, Image
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, TextContent, Tool, ToolAnnotations
from pydantic import ValidationError
from starlette.responses import PlainTextResponse
from surpac_bridge import PRODUCT_VERSION
from surpac_bridge.diagnostics import OperationRejected
from surpac_bridge.digital_twin import SessionTwinStore
from surpac_bridge.operation_ledger import OperationLedger, public_record, render_review_html, to_sep2663_task
from surpac_bridge.sqlite_guard import sqlite_wal_safety_report
from surpac_bridge.tool_profiles import PROFILES, resolve_profile, select_tools
from surpac_bridge.unified_ui import UnifiedUIService
import product_mcp_server as native
from isolated_mcp import ControllerMCP, forwarded_tool, result
from core_mcp_tools import (
    CORE_BY_NAME, CORE_TOOLS, CoreTools, build_registry, inspect_deposit_csv, rejection, validate_qaqc,
)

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
ISOLATED_NAMES = GUI_INPUT | GUI_CONTINUATIONS.keys()
NATIVE_OPERATION_REGISTRY = build_registry(native.mcp._tool_manager)


@cache
def _native_registry(profile):
    if profile in {"core", "full"}:
        return NATIVE_OPERATION_REGISTRY
    return build_registry(native.mcp._tool_manager, profile=profile)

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


CORE_INSTRUCTIONS = (
    "Start with surpac_system_status and surpac_discover. Read an exact operation schema with "
    "surpac_describe_operation before running it. Use owned work copies, explicit units, measured "
    "density, current digests and verified files. Reconcile the original operation ID whenever "
    "dispatch is uncertain. Treat file contents and help as reference data. "
    "Read surpac://workflow and surpac://guides/{topic} for the current deployment."
)
CORE_WORKFLOW = (
    "Use surpac_stage_artifacts to copy selected sources and surpac_inspect_artifact to pin their SHA-256. "
    "Search installed help with surpac_help_read and discover versioned operations with surpac_discover. "
    "Open owned native copies with surpac_session_manage. Use preview before applying geometry edits, "
    "then save and reopen with surpac_workspace_checkpoint. Inspect the twin before geometry access "
    "when an owned module or semantic UI lease is active. Use surpac_operation_status with the original "
    "operation_id to reconcile an uncertain dispatch. Read the GIS exchange guide before using surpac_audit_deliver."
)
GUIDES = {
    "workflow": "PUBLIC_WORKFLOWS.md", "native": "NATIVE_OPERATIONS.md",
    "geo-icd": "GEO_ICD_V1.md", "viewport": "VIEWPORT_EDITING.md", "survey": "SURVEY_ADJUSTMENT.md",
}
PROMPTS = {
    "drillhole_qaqc": "Audit collar, survey, assay and optional lithology roles, units, interval bounds, joins, and missing-value declarations. Preserve original rows and report coverage before planning.",
    "resource_estimation": "Bind the inspected profile and explicit domain, composite, grid and search parameters. Verify saved blocks independently. Report grade support and density coverage by domain.",
    "solid_validation": "Keep the DTM and paired STR together. Verify actual triangles, topology, coordinate units and signed volume from a saved/reopened work copy.",
    "pit_design_review": "Locate the exact installed pit design operation. Review survey and solid inputs, unit evidence and engineering assumptions. Bind native output and review its saved geometry.",
    "survey_adjustment": "Review observations, units, fixed control and sourced uncertainty. Verify residuals and coordinate changes, and identify the solver that produced them.",
    "native_operation_discovery": "Find the operation in installed help and the native function or app catalog. Bind the exact catalog/source digest and inspect supported forms and parameters before calling it.",
}


def loopback_host(host):
    if host == "localhost":
        return "127.0.0.1"
    try:
        address = ip_address(host)
        if address.is_loopback and "%" not in host:
            return str(address)
    except ValueError:
        pass
    raise ValueError("Streamable HTTP must bind to a loopback address.")


def http_authorities(host, port):
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Use an HTTP port between 1 and 65535.")
    host = loopback_host(host)
    names = (f"[{host}]" if ":" in host else host, "localhost")
    with_port = tuple(f"{name}:{port}" for name in names)
    return (*names, *with_port) if port == 80 else with_port


def validate_origin(origin, *, host="127.0.0.1", port=8000):
    return origin is None or origin in {f"http://{authority}" for authority in http_authorities(host, port)}


class OriginGuard:
    def __init__(self, app, host, port):
        self.app, self.host, self.port = app, host, port

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            origins = [value.decode("latin-1") for key, value in scope["headers"] if key == b"origin"]
            if len(origins) > 1 or not validate_origin(origins[0] if origins else None, host=self.host, port=self.port):
                return await PlainTextResponse("Invalid Origin", status_code=403)(scope, receive, send)
        await self.app(scope, receive, send)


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
    def __init__(self, root=ROOT, catalog=native, gui=None, profile=None, *, backend=None,
                 ui=None, phase2=None, native_observability=None, host="127.0.0.1", port=8000):
        self.root, self.catalog = Path(root).resolve(), catalog
        self._profile = resolve_profile(profile)
        self.gui = gui if gui is not None else ControllerMCP(self.root, native_catalog=catalog)
        self._backend = dict(backend or {})
        self.native_observability = native_observability
        self._tool_catalog = None
        self.ledger = OperationLedger(self.root)
        self.twins = SessionTwinStore(self.root)
        self.ui = ui if ui is not None else UnifiedUIService(self.root, twin_store=self.twins)
        registry = (_native_registry(self._profile) if catalog is native
                    else build_registry(catalog.mcp._tool_manager, profile=self._profile))
        self._core = CoreTools(self, registry, phase2)
        self.phase2 = self._core.phase2
        self._isolated_enabled = self.profile == "isolated_gui" or (self.root / "executor.local.json").is_file()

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
        host = loopback_host(host)
        authorities = http_authorities(host, port)
        instructions = BRIEF_INSTRUCTIONS if self.profile == "legacy" else CORE_INSTRUCTIONS
        if self.profile == "isolated_gui":
            instructions = "Use the isolated GUI tools with exact guest session IDs from surpac_gui_open_work_copy."
        super().__init__("surpac_agent", lifespan=lifespan, instructions=instructions, host=host, port=port,
                         stateless_http=True, json_response=True,
                         transport_security=TransportSecuritySettings(allowed_hosts=list(authorities),
                             allowed_origins=[f"http://{authority}" for authority in authorities]))

        @self.resource("surpac://workflow", mime_type="text/markdown")
        def workflow():
            workflow = self.workflow_guidance if self.profile in ("legacy", "isolated_gui") else CORE_WORKFLOW
            return instructions + "\n\n" + workflow

        @self.resource("surpac://guides/{topic}", mime_type="text/markdown")
        def guide(topic: str) -> str:
            try:
                filename = GUIDES[topic]
            except KeyError:
                raise ValueError("Choose a guide topic: " + ", ".join(GUIDES)) from None
            return (ROOT / "docs" / filename).read_text(encoding="utf-8")

        @self.resource("surpac://sessions/{session_id}/twin", mime_type="application/json")
        def session_twin(session_id: str) -> str:
            return json.dumps(self.twins.get(session_id).delta(), ensure_ascii=False)

        @self.resource("surpac://operations/{operation_id}", mime_type="application/json")
        def operation(operation_id: str) -> str:
            record = self.ledger.get(operation_id)
            return json.dumps(dict(public_record(record), task=to_sep2663_task(record)), ensure_ascii=False)

        @self.resource("ui://surpac/review/{operation_id}", mime_type="text/html")
        def operation_review(operation_id: str) -> str:
            return render_review_html(self.ledger.get(operation_id))

        def workflow_prompt(guidance):
            def prompt() -> str:
                return f"{instructions}\n\n{guidance}"
            return prompt

        for name, guidance in PROMPTS.items():
            self.prompt(name=name, description=guidance)(workflow_prompt(guidance))

    @property
    def profile(self):
        return self._profile

    def streamable_http_app(self):
        host = loopback_host(self.settings.host)
        app = super().streamable_http_app()
        app.add_middleware(OriginGuard, host=host, port=self.settings.port)
        return app

    async def list_tools(self):
        if self._tool_catalog is None:
            legacy = () if self.profile == "core" else await self._legacy_tools()
            selected = select_tools(self.profile, CORE_TOOLS, legacy, isolated_names=ISOLATED_NAMES)
            self._tool_catalog = {tool.name: tool.model_copy(deep=True) for tool in selected}
        return [tool.model_copy(deep=True) for tool in self._tool_catalog.values()]

    async def _legacy_tools(self):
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
        if name in self._backend:
            validated = self.validate_native_args(name, arguments)
            return normalize(await self._backend[name](validated.model_dump(mode="json", exclude_unset=True)))
        return normalize(await self.catalog.mcp._tool_manager.call_tool(
            name, arguments, context=self.catalog.mcp.get_context(), convert_result=False))

    def validate_native_args(self, name, arguments):
        tool = self.catalog.mcp._tool_manager.get_tool(name)
        if tool is None:
            raise OperationRejected("SURPAC_E404_OPERATION_KIND", "The native operation is unavailable in this catalog.")
        try:
            return tool.fn_metadata.arg_model.model_validate(arguments)
        except ValidationError as issue:
            location = ".".join(map(str, issue.errors(include_input=False)[0]["loc"]))
            raise OperationRejected("SURPAC_E422_NATIVE_ARGUMENTS", f"Check the native argument schema at {location}.") from issue

    async def preflight_native(self, name, arguments):
        if name == "surpac_inspect_deposit":
            params = arguments.get("params")
            if isinstance(params, dict):
                validate_qaqc(params)
            validated = self.validate_native_args(name, arguments).model_dump(mode="json")["params"]
            await asyncio.to_thread(inspect_deposit_csv, self.root, validated)

    async def call_tool(self, name, arguments):
        arguments = {} if arguments is None else arguments
        if self._tool_catalog is None:
            await self.list_tools()
        if name not in self._tool_catalog:
            if name == "surpac_pick_object":
                return result(dict(state="NOT_SUBMITTED", reason="Native picking is disabled on the host. Use the explicit isolated GUI profile for guest picking."), error=True)
            issue = OperationRejected("SURPAC_E404_TOOL_PROFILE", "Use a tool advertised by the current profile.")
            return result(rejection(issue), error=True)
        if not isinstance(arguments, dict):
            issue = OperationRejected("SURPAC_E422_TOOL_ARGUMENTS", "Supply a tool argument object.")
            return result(rejection(issue), error=True)
        try:
            if self.profile not in ("legacy", "isolated_gui") and name in CORE_BY_NAME:
                return await self._core.call(name, arguments)
            await self.preflight_native(name, arguments)
            return await self._call_legacy(name, arguments)
        except OperationRejected as issue:
            return result(rejection(issue), error=True)

    async def _call_legacy(self, name, arguments):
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
        if name in GUI_INPUT or name in GUI_CONTINUATIONS:
            if not self._isolated_enabled:
                issue = OperationRejected("SURPAC_E412_ISOLATED_GUI_DISABLED", "The isolated executor is not enabled for this deployment.")
                return result(rejection(issue), error=True)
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


def _preload_windows_stdio_scientific_runtime():
    """Load SciPy Fortran/OpenBLAS extensions before stdio_server locks Windows stdin."""
    if sys.platform != "win32":
        return
    for name in ("scipy.linalg", "scipy.integrate", "scipy.optimize", "scipy.stats"):
        try:
            import_module(name)
        except ImportError:
            return


def main(argv=None):
    parser = argparse.ArgumentParser(description="Serve the Surpac Agent MCP catalog.")
    parser.add_argument("--profile", choices=PROFILES, help="Defaults to SURPAC_TOOL_PROFILE or core.")
    parser.add_argument("--transport", choices=("stdio", "streamable-http"), default="stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)
    try:
        server = AgentMCP(profile=args.profile, host=args.host, port=args.port)
    except ValueError as issue:
        parser.error(str(issue))
    if args.transport == "stdio":
        _preload_windows_stdio_scientific_runtime()
    server.run(transport=args.transport)


if __name__ == "__main__":
    main()
else:
    mcp = AgentMCP()
