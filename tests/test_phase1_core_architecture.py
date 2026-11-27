from __future__ import annotations

import asyncio
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock, patch

import httpx
from jsonschema import Draft202012Validator
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import LATEST_PROTOCOL_VERSION
from pydantic import AnyUrl
from PIL import Image
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from agent_mcp import AgentMCP, main, validate_origin
from surpac_bridge.commit_boundary import CANCELLED_CONFIRMED, COMMITTED, DISPATCHING, OUTCOME_UNKNOWN, PREPARED
from surpac_bridge.diagnostics import EnvelopeLevel, OperationRejected, UserInputRequired, make_diagnostic
from surpac_bridge.digital_twin import SurpacSessionDigitalTwin
from surpac_bridge.operation_ledger import (
    AWAITING_USER, DispatchResult, OperationLedger, extract_trace_context, to_sep2663_task,
)
from surpac_bridge.unified_ui import UnifiedUIService


CORE_NAMES = tuple("surpac_" + name for name in """
    system_status discover describe_operation help_read stage_artifacts inspect_artifact session_manage
    workspace_checkpoint geometry_query geometry_edit viewport operation_run operation_status ir_run
    ui_observe ui_act ui_capture ui_release workflow_dag audit_deliver
""".split())
LEGACY_NAMES_SHA = "dda1387fcf8c0688608cb613f0b161c000b3984085042a64faad3c61e40c8f92"
LEGACY_SCHEMA_SHA = "410b1b2e574f0d7b1c9b08382e972d20b51b2f02fb03b1243943b9fa894ff0bc"
TEMPLATES = {"surpac://guides/{topic}", "surpac://sessions/{session_id}/twin",
             "surpac://operations/{operation_id}", "ui://surpac/review/{operation_id}"}
PROMPTS = {"drillhole_qaqc", "resource_estimation", "solid_validation", "pit_design_review",
           "survey_adjustment", "native_operation_discovery"}


def pack(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def catalog_json(tools):
    return pack([tool.model_dump(mode="json", exclude_none=True) for tool in tools])


def project_temp(test):
    directory = tempfile.TemporaryDirectory(dir=ROOT / "tests", prefix="phase1-")
    test.addCleanup(directory.cleanup)
    return Path(directory.name)


async def contents(agent, uri):
    return (await agent.read_resource(AnyUrl(uri)))[0].content


class StaticCatalogTests(unittest.IsolatedAsyncioTestCase):
    async def test_exact_core_tools_schemas_size_annotations_and_statelessness(self):
        root = project_temp(self)
        with patch.dict(os.environ):
            os.environ.pop("SURPAC_TOOL_PROFILE", None)
            a = AgentMCP(root)
            self.assertEqual(a.profile, "core")
            os.environ["SURPAC_TOOL_PROFILE"] = "legacy"
            self.assertEqual(AgentMCP(root).profile, "legacy")
            b = AgentMCP(root, profile="core")
        listed = await a.list_tools()
        self.assertEqual(tuple(t.name for t in listed), CORE_NAMES)
        initial = catalog_json(listed)
        self.assertLessEqual(len(initial), 22_000)
        for item in listed:
            with self.subTest(tool=item.name):
                self.assertIsNotNone(item.outputSchema)
                Draft202012Validator.check_schema(item.outputSchema)
                Draft202012Validator.check_schema(item.inputSchema)
                self.assertFalse(item.inputSchema["additionalProperties"])
                self.assertNotIn("params", item.inputSchema["properties"])
                self.assertNotIn("$defs", item.inputSchema)
                self.assertIs(item.annotations.openWorldHint, False)
        by_name = {t.name: t for t in listed}
        self.assertEqual(by_name["surpac_geometry_edit"].inputSchema["properties"]["stage"]["enum"], ["preview", "apply"])
        self.assertIs(by_name["surpac_geometry_query"].annotations.readOnlyHint, True)
        self.assertIs(by_name["surpac_geometry_edit"].annotations.destructiveHint, True)
        self.assertIs(by_name["surpac_ui_capture"].annotations.readOnlyHint, False)
        self.assertIs(by_name["surpac_ui_act"].annotations.idempotentHint, True)
        self.assertIs(by_name["surpac_stage_artifacts"].annotations.idempotentHint, True)
        status = await a.call_tool("surpac_system_status", {})
        self.assertFalse(status.isError)
        Draft202012Validator(by_name["surpac_system_status"].outputSchema).validate(status.structuredContent)
        self.assertEqual(status.structuredContent["tool_count"], 20)
        discovery = await a.call_tool("surpac_discover", {"group": "deposit", "limit": 1})
        self.assertEqual(discovery.structuredContent["next_offset"], 1)
        op_id = discovery.structuredContent["operations"][0]["op_id"]
        describe = await b.call_tool("surpac_describe_operation", {"op_id": op_id})
        self.assertIn("conventions", describe.structuredContent["operation"]["input_schema"]["required"])
        blocked = await a.call_tool("surpac_get_capabilities", {})
        self.assertEqual(blocked.structuredContent["diagnostic"]["code"], "SURPAC_E404_TOOL_PROFILE")
        listed[0].inputSchema["properties"]["tampered"] = {}
        (root / "executor.local.json").write_text("{}", encoding="utf-8")
        self.assertEqual(catalog_json(await a.list_tools()), initial)
        self.assertEqual(catalog_json(await b.list_tools()), initial)
        self.assertFalse((root / "runs").exists())

    async def test_static_legacy_hashes_and_additional_profiles(self):
        root = project_temp(self)
        # Selecting a deployment profile requires no application startup.
        legacy = AgentMCP(root, profile="legacy")
        ordered = sorted(await legacy.list_tools(), key=lambda t: t.name)
        self.assertEqual(len(ordered), 110)
        self.assertEqual(hashlib.sha256(pack([t.name for t in ordered])).hexdigest(), LEGACY_NAMES_SHA)
        self.assertEqual(hashlib.sha256(pack([[t.name, t.inputSchema] for t in ordered])).hexdigest(), LEGACY_SCHEMA_SHA)
        for profile, required in {"resource": "surpac_submit_deposit_model", "mining": "surpac_app_call",
                                  "survey": "surpac_prepare_survey_adjustment", "full": "surpac_get_capabilities"}.items():
            with self.subTest(profile=profile):
                server = AgentMCP(root, profile=profile)
                names = [t.name for t in await server.list_tools()]
                self.assertEqual(names[:20], list(CORE_NAMES))
                self.assertEqual(len(names), len(set(names)))
                self.assertIn(required, names)
                self.assertFalse(any(name.startswith("surpac_gui_") for name in names))
        absent = await legacy.call_tool("surpac_gui_list_sessions", {})
        self.assertEqual(absent.structuredContent["diagnostic"]["code"], "SURPAC_E412_ISOLATED_GUI_DISABLED")
        isolated = AgentMCP(root, profile="isolated_gui")
        names = {t.name for t in await isolated.list_tools()}
        self.assertIn("surpac_gui_open_work_copy", names)
        self.assertNotIn("surpac_open_work_copy", names)
        self.assertFalse((root / "runs").exists())

    async def test_templates_prompts_and_escaped_html_are_readable(self):
        root = project_temp(self)
        agent = AgentMCP(root, profile="core")
        self.assertEqual({str(t.uriTemplate) for t in await agent.list_resource_templates()}, TEMPLATES)
        self.assertEqual({p.name for p in await agent.list_prompts()}, PROMPTS)
        for name in PROMPTS:
            self.assertTrue((await agent.get_prompt(name)).messages[0].content.text)
        self.assertIn("surpac_query_view_vertices", (await contents(agent, "surpac://guides/viewport")))
        self.assertIn("geo-icd/v1", (await contents(agent, "surpac://guides/geo-icd")))
        self.assertIn("surpac_discover", (await contents(agent, "surpac://workflow")))
        self.assertEqual(json.loads(await contents(agent, "surpac://sessions/sample/twin"))["revision"], 0)
        hostile = '<img src=x onerror="run()">&'
        record = agent.ledger.submit("local", "deposit.report@1", {"raw": hostile}, "test-html",
            executor=lambda _: {"artifacts": [{"path": hostile, "sha256": "a" * 64}], "missing_evidence": [hostile]})
        op = record["operation_id"]
        public = json.loads(await contents(agent, f"surpac://operations/{op}"))
        self.assertEqual(public["task"]["status"], "completed")
        self.assertNotIn("args", public)
        page = await contents(agent, f"ui://surpac/review/{op}")
        self.assertIn("&lt;img src=x onerror=&quot;run()&quot;&gt;&amp;", page)
        self.assertIn("default-src 'none'", page)
        self.assertNotIn(hostile, page)

    async def test_core_geometry_stage_contract_and_active_module_preflight(self):
        root = project_temp(self)
        preview = AsyncMock(return_value={"state": "SUCCEEDED", "preview_id": "delta"})
        apply = AsyncMock(return_value={"state": "SUCCEEDED", "reopened": False})
        agent = AgentMCP(root, profile="core", backend={"surpac_preview_change": preview, "surpac_apply_change": apply})
        base = {"session_id": "owned", "command_id": "preview"}
        invalid = await agent.call_tool("surpac_geometry_edit", dict(base, stage="preview", preview_id="delta"))
        self.assertEqual(invalid.structuredContent["diagnostic"]["code"], "SURPAC_E422_STAGE_ARGUMENTS")
        change = {"operation": "reverse_segment", "string_id": 1, "segment_index": 0}
        target = {"session_id": "owned", "layer": "layer", "digest": "1" * 64}
        with agent.twins.update("owned") as twin:
            twin.observe_field("active_module", "Variogram model", source="test:opaque-window")
        blocked = await agent.call_tool("surpac_geometry_edit", dict(base, stage="preview", target=target, change=change))
        self.assertEqual(blocked.structuredContent["diagnostic"]["code"], "SURPAC_E204_MODULE_CONTEXT_ACTIVE")
        preview.assert_not_awaited()
        with agent.twins.update("owned") as twin:
            twin.invalidate("window_switch")
        reply = await agent.call_tool("surpac_geometry_edit", dict(base, stage="preview", target=target, change=change))
        self.assertFalse(reply.isError, reply.structuredContent)
        self.assertEqual(reply.structuredContent["result"]["preview_id"], "delta")
        reply = await agent.call_tool("surpac_geometry_edit", dict(base, command_id="apply", stage="apply", preview_id="delta"))
        self.assertFalse(reply.isError, reply.structuredContent)
        self.assertEqual(apply.await_args.args[0]["params"]["preview_id"], "delta")

    async def test_stage_then_inspect_batch_and_exact_sha(self):
        root = project_temp(self)
        source = root / "source.csv"
        source.write_bytes(b"id,x,y\nA,1,2\n")
        agent = AgentMCP(root, profile="core")
        request = {"batch_id": "stage-test", "files": {"collar": str(source)}}
        first = await agent.call_tool("surpac_stage_artifacts", request)
        self.assertFalse(first.isError, first.structuredContent)
        item = first.structuredContent["result"]["files"][0]
        self.assertEqual((root / item["path"]).read_bytes(), source.read_bytes())
        second = await agent.call_tool("surpac_stage_artifacts", request)
        self.assertTrue(second.structuredContent["result"]["reused"])
        verified = await agent.call_tool("surpac_inspect_artifact", {"artifact": item["path"], "expected_sha256": item["sha256"]})
        self.assertEqual(verified.structuredContent["result"]["sha256"], item["sha256"])
        changed = await agent.call_tool("surpac_inspect_artifact", {"artifact": item["path"], "expected_sha256": "0" * 64})
        self.assertEqual(changed.structuredContent["diagnostic"]["code"], "SURPAC_E412_ARTIFACT_SHA_MISMATCH")

    async def test_reconcile_compiled_ir_through_original_native_function_handle(self):
        root = project_temp(self)
        pin = {"session_id": "owned", "command_id": "ir"}
        submit = AsyncMock(return_value=dict(pin, state="SUBMITTED", commit_state=PREPARED))
        status = AsyncMock(return_value=dict(pin, state="RETURNED_OK", commit_state=COMMITTED))
        agent = AgentMCP(root, profile="core", backend={"surpac_scl_call": submit, "surpac_function_get": status})
        value = await agent.call_tool("surpac_ir_run", dict(pin, idempotency_key="native-check",
            program=[{"id": "count", "receiver": "sclDatabases", "method": "SclCountItems", "args": []}],
            sources=[{"document_id": "installed-scl-reference", "source_sha256": "1" * 64}]))
        self.assertEqual(value.structuredContent["state"], OUTCOME_UNKNOWN)
        self.assertEqual(value.structuredContent["envelope_level"], EnvelopeLevel.L2_COMPILED_IR)
        recovered = await agent.call_tool("surpac_operation_status", {
            "operation_id": value.structuredContent["operation_id"], "action": "reconcile"})
        self.assertFalse(recovered.isError, recovered.structuredContent)
        self.assertEqual(recovered.structuredContent["state"], "VERIFIED_PARTIAL")
        status.assert_awaited_once_with({"params": pin})
        submit.assert_awaited_once()


class LedgerAndTwinTests(unittest.TestCase):
    def test_concurrent_idempotency_conflict_and_durable_reconciliation(self):
        root = project_temp(self)
        other = OperationLedger(root)

        def reserve(_):
            return OperationLedger(root).reserve("user", "deposit.estimate@1", {"plan": "frozen"}, "run")

        with ThreadPoolExecutor(max_workers=4) as pool:
            records = list(pool.map(reserve, range(8)))
        self.assertEqual(sum(not r["reused"] for r in records), 1)
        self.assertEqual(len({r["operation_id"] for r in records}), 1)
        original = records[0]
        op = original["operation_id"]
        with self.assertRaisesRegex(OperationRejected, "SURPAC_E409_IDEMPOTENCY_CONFLICT"):
            other.reserve("user", "deposit.estimate@1", {"plan": "changed"}, "run")
        self.assertNotEqual(other.reserve("another", "deposit.estimate@1", {}, "run")["operation_id"], op)
        dispatch = other.begin_dispatch(op, expected_revision=original["revision"])
        self.assertEqual(dispatch["state"], DISPATCHING)
        self.assertIsNone(other.begin_dispatch(op, expected_revision=original["revision"]))
        self.assertEqual(to_sep2663_task(other.get(op))["status"], "working")
        self.assertEqual(other.request_cancel(op)["state"], "CANCEL_REQUESTED")
        self.assertEqual(other.get(op)["effect_state"], OUTCOME_UNKNOWN)
        receipt = other.reconcile(op, lambda _: DispatchResult(COMMITTED, {"verified": True}, "runs/native/verified.json"))
        self.assertEqual(receipt["state"], COMMITTED)
        self.assertEqual(other.get(op)["diagnostic"]["evidence_ref"], "runs/native/verified.json")
        called = []
        other.submit("user", "deposit.estimate@1", {"plan": "frozen"}, "run", executor=called.append)
        self.assertEqual(called, [])

    def test_user_prompt_binding_trace_context_and_four_protection_levels(self):
        ledger = OperationLedger(project_temp(self))
        for level in EnvelopeLevel:
            self.assertEqual(make_diagnostic("SURPAC_OK", "Observed", envelope_level=level)["envelope_level"], level)
        trace = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"
        expected_trace = {"traceparent": trace, "tracestate": "origin=ok"}
        self.assertEqual(extract_trace_context(dict(expected_trace, ignored="not trace metadata")), expected_trace)
        self.assertEqual(extract_trace_context({"traceparent": "00-" + "0" * 32 + "-00f067aa0ba902b7-01"}), {})
        first = ledger.reserve("user", "deposit.report@1", {}, "prompt", trace_context=expected_trace)
        op = first["operation_id"]
        prompted = ledger.record_preflight(op, UserInputRequired("SURPAC_I_INPUT_REQUIRED", "Confirm source", ["reason"]),
                                         expected_revision=first["revision"])
        prompt = prompted["awaiting_user"]
        self.assertEqual(prompted["state"], AWAITING_USER)
        self.assertEqual(prompted["trace_context"], expected_trace)
        self.assertEqual(prompt["plan_digest"], first["intent_digest"])
        task = to_sep2663_task(prompted)
        self.assertEqual((task["resultType"], task["status"]), ("complete", "input_required"))
        self.assertEqual(task["inputRequests"][prompt["question_id"]]["method"], "elicitation/create")
        with self.assertRaisesRegex(OperationRejected, "SURPAC_E412_INPUT_REVISION"):
            ledger.submit_user_input(op, prompt["question_id"], {"reason": "source"}, first["revision"])
        with self.assertRaisesRegex(OperationRejected, "SURPAC_E422_INPUT_FIELDS"):
            ledger.submit_user_input(op, prompt["question_id"], {}, prompt["resume_revision"])
        resumed = ledger.submit_user_input(op, prompt["question_id"], {"reason": "source"}, prompt["resume_revision"])
        self.assertEqual(resumed["state"], PREPARED)
        self.assertEqual(ledger.request_cancel(op)["state"], CANCELLED_CONFIRMED)
        self.assertEqual(to_sep2663_task(ledger.get(op))["status"], "cancelled")

    def test_twin_field_provenance_delta_invalidation_and_known_blocker(self):
        twin = SurpacSessionDigitalTwin("test")
        revision = twin.observe_snapshot({"active_layer": "bench", "active_module": "Dynamic Shells"},
                                         source="native", observed_at="2026-11-26T00:00:00Z")
        self.assertEqual(twin.fields["active_layer"], {"value": "bench", "observed_at": "2026-11-26T00:00:00Z",
            "source": "native", "generation": 0, "revision": revision, "certainty": "CONFIRMED"})
        self.assertEqual(twin.preflight_check("geometry_edit")["diagnostic"]["code"], "SURPAC_E204_MODULE_CONTEXT_ACTIVE")
        self.assertIsNone(twin.preflight_check("ui_observe"))
        twin.invalidate("window_switch")
        delta = twin.delta(revision)
        self.assertEqual(delta["mode"], "delta")
        self.assertEqual(delta["fields"]["active_module"]["certainty"], "STALE")
        self.assertNotIn("active_layer", delta["fields"])
        self.assertIsNone(twin.preflight_check("geometry_edit"))
        twin.invalidate("reconnect")
        self.assertEqual(twin.delta(revision)["mode"], "full")
        self.assertEqual(twin.fields["active_layer"]["certainty"], "UNKNOWN")
        with self.assertRaisesRegex(ValueError, "stale session generation"):
            twin.observe_field("active_layer", "old", source="old-session", generation=0)


class NativeControls:
    def __init__(self, name, windows=()):
        self.name = name
        self.windows = list(windows)
        self.label = "Run"
        self.actions = []
        self.active = False
        self.capture_result = None

    def probe(self, session_id):
        return list(self.windows)

    def begin(self, session_id):
        reused, self.active = self.active, True
        return dict(reused=reused, state="ACTIVE", channel="native-dialogs" if self.name == "win32" else "java")

    def observe(self, session_id, *, window_id=None, dialog_id=None, **_):
        window = self.windows[0]
        if self.name == "win32":
            control = dict(hwnd=301, control_id=21, text=self.label, enabled=True)
            return dict(observation_id="dialog", dialog=window, controls=[control], buttons=[control])
        return dict(observation_id="current", window_id=window_id, nodes=[{
            "node_id": "run", "runtime_id": [1], "role": "push button", "name": self.label,
            "action": True, "states": "enabled", "action_names": ["click"],
        }])

    def act(self, *args, **kwargs):
        self.actions.append((args, kwargs))
        return {"state": "SUCCEEDED"}

    def capture(self, session_id, window_id):
        return self.capture_result

    def end(self, session_id, observation_id=None):
        self.active = False
        return {"state": "ENDED"}


class UnifiedUITests(unittest.IsolatedAsyncioTestCase):
    async def test_auto_routing_deltas_stale_actions_capture_and_release(self):
        root = project_temp(self)
        java = NativeControls("jab", [{"window_id": 10, "process_generation": "1", "class": "SunAwtFrame"}])
        win32 = NativeControls("win32")
        uia = NativeControls("uia")
        ui = UnifiedUIService(root, java_service=java, dialog_service=win32, module_service=uia)
        agent = AgentMCP(root, profile="core", ui=ui)
        session = {"session_id": "owned"}
        first = (await agent.call_tool("surpac_ui_observe", session)).structuredContent
        self.assertEqual(first["backend"], "jab")
        ref = first["nodes"][0]["ref"]
        java.label = "Run reviewed"
        second = (await agent.call_tool("surpac_ui_observe", dict(session, base_revision=first["observation_revision"]))).structuredContent
        self.assertEqual(second["mode"], "delta")
        self.assertEqual(second["changed"][0]["ref"], ref)
        stale = await agent.call_tool("surpac_ui_act", dict(session, ref=ref, action="invoke", observation_revision=first["observation_revision"]))
        self.assertEqual(stale.structuredContent["diagnostic"]["code"], "SURPAC_E301_STALE_OBSERVATION")
        self.assertEqual(java.actions, [])
        args = dict(session, ref=ref, action="invoke", observation_revision=second["observation_revision"])
        first_action, second_action = await asyncio.gather(*(agent.call_tool("surpac_ui_act", args) for _ in range(2)))
        self.assertEqual(sum(not reply.isError for reply in (first_action, second_action)), 1)
        self.assertEqual(len(java.actions), 1)
        self.assertEqual(java.actions[0][1], {"action_name": "click"})
        win32.windows = [{"hwnd": 20, "process_start_time": "1", "title": "Confirmation"}]
        dialog = (await agent.call_tool("surpac_ui_observe", dict(session, base_revision=second["observation_revision"]))).structuredContent
        self.assertEqual((dialog["backend"], dialog["mode"]), ("win32", "full"))
        win32.windows = []
        uia.windows = [{"window_id": 30, "process_generation": "2", "title": "Dynamic Shells"}]
        module = (await agent.call_tool("surpac_ui_observe", session)).structuredContent
        self.assertEqual(module["backend"], "uia")
        self.assertEqual(ui.twins.get("owned").preflight_check("geometry_read")["diagnostic"]["code"], "SURPAC_E204_MODULE_CONTEXT_ACTIVE")
        image = Image.new("RGB", (2, 3), "navy")
        artifact = "runs/surface.png"
        image.save(root / artifact)
        uia.capture_result = {"image": {"artifact": artifact, "sha256": hashlib.sha256((root / artifact).read_bytes()).hexdigest()}}
        captured = await agent.call_tool("surpac_ui_capture", session)
        self.assertFalse(captured.isError)
        self.assertEqual(captured.content[1].type, "image")
        released = await agent.call_tool("surpac_ui_release", dict(session, observation_revision=module["observation_revision"]))
        self.assertFalse(released.isError)
        self.assertFalse(uia.active)
        self.assertEqual(released.structuredContent["geometry_preflight"]["diagnostic"]["code"], "SURPAC_E204_MODULE_CONTEXT_ACTIVE")


class TransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_stdio_legacy_profile(self):
        parameters = StdioServerParameters(command=sys.executable, cwd=ROOT, args=[
            "-X", "utf8", "-B", str(ROOT / "tools" / "agent_mcp.py"), "--profile", "legacy"])
        async with asyncio.timeout(30), stdio_client(parameters) as (read, write), ClientSession(read, write) as client:
            initialized = await client.initialize()
            self.assertFalse(initialized.capabilities.tools.listChanged)
            names = sorted(item.name for item in (await client.list_tools()).tools)
            self.assertEqual(hashlib.sha256(pack(names)).hexdigest(), LEGACY_NAMES_SHA)

    async def test_real_loopback_stateless_streamable_http_and_origin(self):
        root = project_temp(self)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            agent = AgentMCP(root, profile="core", port=port)
            server = uvicorn.Server(uvicorn.Config(agent.streamable_http_app(), log_level="error", lifespan="on", ws="none"))
            serving = asyncio.create_task(server.serve(sockets=[listener]))
            try:
                async with asyncio.timeout(10):
                    while not server.started:
                        if serving.done():
                            await serving
                            self.fail("Loopback server exited before accepting HTTP")
                        await asyncio.sleep(0.01)
                origin = f"http://127.0.0.1:{port}"
                headers = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": LATEST_PROTOCOL_VERSION}

                async def rpc(client, method, request_id, params=None, more_headers=()):
                    body = {"jsonrpc": "2.0", "id": request_id, "method": method}
                    if params is not None:
                        body["params"] = params
                    return await client.post("/mcp", json=body, headers=[*headers.items(), *more_headers])

                async with (httpx.AsyncClient(base_url=origin, trust_env=False) as first,
                            httpx.AsyncClient(base_url=origin, trust_env=False) as second):
                    initialized = await rpc(first, "initialize", 1, {"protocolVersion": LATEST_PROTOCOL_VERSION,
                        "capabilities": {}, "clientInfo": {"name": "architecture-test", "version": "1"}})
                    self.assertEqual(initialized.status_code, 200, initialized.text)
                    self.assertFalse(initialized.json()["result"]["capabilities"]["tools"]["listChanged"])
                    a, b = await asyncio.gather(rpc(first, "tools/list", 2), rpc(second, "tools/list", 3,
                                                                                 more_headers=[("Origin", origin)]))
                    self.assertEqual(a.status_code, 200, a.text)
                    self.assertEqual(b.status_code, 200, b.text)
                    self.assertNotIn("mcp-session-id", a.headers)
                    self.assertNotIn("mcp-session-id", b.headers)
                    self.assertEqual(a.json()["result"], b.json()["result"])
                    self.assertEqual(tuple(tool["name"] for tool in a.json()["result"]["tools"]), CORE_NAMES)
                    status = await rpc(second, "tools/call", 4, {"name": "surpac_system_status", "arguments": {}})
                    self.assertEqual(status.json()["result"]["structuredContent"]["tool_count"], 20)
                    trace = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"
                    measured = await rpc(first, "tools/call", 8, {"name": "surpac_operation_run", "arguments": {
                        "op_id": "survey.measure@1", "arguments": {"point_a": [0, 0, 0], "point_b": [3, 4, 12]},
                        "idempotency_key": "wire-receipt"}, "_meta": {"traceparent": trace, "ignored": "metadata"}})
                    operation = measured.json()["result"]["structuredContent"]
                    self.assertEqual(operation["state"], COMMITTED, operation)
                    self.assertEqual(operation["trace_context"], {"traceparent": trace})
                    inspected = await rpc(second, "tools/call", 9, {"name": "surpac_operation_status",
                                                                      "arguments": {"operation_id": operation["operation_id"]}})
                    self.assertEqual(inspected.json()["result"]["structuredContent"]["state"], COMMITTED)
                    unchanged = await rpc(second, "tools/list", 10)
                    self.assertEqual(a.json()["result"], unchanged.json()["result"])
                    for invalid in ("null", "https://outside.example", origin + ".outside.example", origin + "/path", ""):
                        denied = await rpc(first, "tools/list", 5, more_headers=[("Origin", invalid)])
                        self.assertEqual(denied.status_code, 403, invalid)
                    duplicate = await rpc(first, "tools/list", 6, more_headers=[("Origin", origin), ("Origin", origin)])
                    self.assertEqual(duplicate.status_code, 403)
                    wrong_host = await rpc(first, "tools/list", 7, more_headers=[("Host", "outside.example")])
                    self.assertGreaterEqual(wrong_host.status_code, 400)
            finally:
                server.should_exit = True
                await asyncio.wait_for(serving, timeout=10)

    def test_cli_rejects_nonloopback_and_checks_explicit_origins(self):
        self.assertTrue(validate_origin(None))
        self.assertTrue(validate_origin("http://127.0.0.1:8000"))
        self.assertTrue(validate_origin("http://localhost:8000"))
        self.assertTrue(validate_origin("http://[::1]:8000", host="::1"))
        self.assertFalse(validate_origin("http://localhost:9999"))
        self.assertFalse(validate_origin("http://localhost:8000@outside.example"))
        with contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as raised:
            main(["--transport", "streamable-http", "--host", "0.0.0.0"])
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("loopback", err.getvalue())


if __name__ == "__main__":
    unittest.main()
