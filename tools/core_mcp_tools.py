"""Flat core MCP tools over the native catalog and the durable operation ledger."""
from __future__ import annotations

import asyncio
from contextlib import nullcontext
from copy import deepcopy
import csv
import json
from pathlib import PurePosixPath

from jsonschema import Draft202012Validator
from mcp.server.fastmcp import Image
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import Tool, ToolAnnotations
from pydantic import ValidationError

from isolated_mcp import result
from phase2_mcp import Phase2Tools, RUN as MINING_RUN, phase2_operations, read_reply
from phase3_mcp import DRILL_GEOMETRY, PHASE3_ROUTE, phase3_operations, run_phase3
from surpac_bridge import geo_icd
from surpac_bridge.commit_boundary import COMMITTED, NOT_SUBMITTED, OUTCOME_UNKNOWN, QUARANTINED, VERIFIED_PARTIAL
from surpac_bridge.diagnostics import EffectState, EnvelopeLevel, OperationRejected, make_diagnostic
from surpac_bridge.image_artifacts import read_png
from surpac_bridge.operation_ledger import (
    DispatchResult, IN_FLIGHT, extract_trace_context, public_record, to_sep2663_task, unknown_outcome,
)
from surpac_bridge.operation_registry import OperationRegistry, OperationSpec
from surpac_bridge.vendor_errata import NATIVE_ENTRY_POINTS, default_firewall


def string(maximum=256):
    return {"type": "string", "minLength": 1, "maxLength": maximum}


def integer(minimum=0, maximum=None):
    schema = {"type": "integer", "minimum": minimum}
    if maximum is not None:
        schema["maximum"] = maximum
    return schema


def choices(*values):
    return {"type": "string", "enum": list(values)}


OBJECT = {"type": "object"}
BOOLEAN = {"type": "boolean"}
ARRAY = {"type": "array"}
ID = {"type": "string", "pattern": r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$"}
IDEMPOTENCY_KEY = {**string(), "pattern": r"\S"}
SHA = {"type": "string", "pattern": r"^[a-f0-9]{64}$"}
OPERATION_ID = {"type": "string", "pattern": r"^[a-f0-9]{32}$"}
PATH = string(512)
UI_BACKEND = choices("auto", "jab", "win32", "uia")
COMMAND = {"session_id": ID, "command_id": ID}
UI_SESSION = {"type": "string", "pattern": r"^[A-Za-z0-9_-]{1,100}$"}
UI_TARGET = {"session_id": UI_SESSION, "backend": UI_BACKEND, "window_id": integer(1)}
READ = (True, False, True)
WRITE = (False, False, False)
REPLAY = (False, False, True)
MUTATE = (False, True, True)
CHANGE = (False, True, False)
LOCAL_PRINCIPAL = "local-surpac-agent"
OPERATION_OUTPUT = {"state": string(), "operation_id": {**OPERATION_ID, "type": ["string", "null"]}, "task": OBJECT}


def tool(suffix, description, inputs, required, outputs, effects=READ):
    readonly, destructive, idempotent = effects
    properties = {
        "ok": BOOLEAN,
        "effect_state": choices(*(state.value for state in EffectState)),
        "diagnostic": {"type": "object", "properties": {"code": string()}, "required": ["code"]},
        **outputs,
    }
    schema = {"type": "object", "properties": inputs, "additionalProperties": False}
    if required:
        schema["required"] = required.split()
    return Tool(name="surpac_" + suffix, description=description, inputSchema=schema,
                outputSchema={"type": "object", "properties": properties,
                              "required": ["ok", "effect_state", "diagnostic"]},
                annotations=ToolAnnotations(readOnlyHint=readonly, destructiveHint=destructive,
                                            idempotentHint=idempotent, openWorldHint=False))


CORE_TOOLS = (
    tool("system_status", "Read deployment capabilities and the selected profile.", {}, "",
         {"profile": string(), "tool_count": integer(), "execution": OBJECT}),
    tool("discover", "Search versioned operations by keyword or group. Use offset for another page.",
         {"query": string(400), "group": string(80), "offset": integer(), "limit": integer(1, 100)}, "",
         {"operations": ARRAY, "count": integer(), "next_offset": {"type": ["integer", "null"]}}),
    tool("describe_operation", "Read the exact argument schema, effects and native pitfalls for an operation.",
         {"op_id": string()}, "op_id", {"operation": OBJECT}),
    tool("help_read", "Search installed official help or read a numbered, optionally SHA-pinned passage. May initialize the local help cache.",
         {"query": string(400), "limit": integer(1, 8), "document_id": string(), "start_line": integer(1),
          "max_lines": integer(1, 120), "expected_sha256": SHA}, "", {"result": OBJECT}, CHANGE),
    tool("stage_artifacts", "Hash and stage data files, including LAS/MDL, or stage an intact DTM/STR pair.",
         {"batch_id": ID, "files": {"type": "object", "minProperties": 1, "maxProperties": 24,
                                    "additionalProperties": string(1024)}, "dtm_path": string(1024)},
         "batch_id", {"result": OBJECT}, REPLAY),
    tool("inspect_artifact", "Inspect local artifact integrity, paired STR and DXF header metadata. Optionally pin SHA.",
         {"artifact": PATH, "expected_sha256": SHA}, "artifact", {"result": OBJECT}),
    tool("session_manage", "List, connect to an exact PID, open an owned work copy, read native state or read the twin.",
         {"action": choices("list", "connect", "open", "state", "twin"), "pid": integer(1), "run_id": ID,
          "artifact": PATH, "session_id": ID, "since_revision": integer()}, "action", {"result": OBJECT}, CHANGE),
    tool("workspace_checkpoint", "Save and reopen a native copy, or restore an existing checkpoint into a new branch.",
         {**COMMAND, "action": choices("save", "restore"), "target": OBJECT, "checkpoint_id": ID},
         "action session_id command_id", {"result": OBJECT}, MUTATE),
    tool("geometry_query", "Query current String geometry. Use a fresh digest for targeting or paging.",
         {"session_id": ID, "layer": string(120), "kind": choices("point", "segment", "string"), "string_ids": ARRAY,
          "segment_index": integer(), "bbox": OBJECT, "near": OBJECT, "descriptions": OBJECT,
          "offset": integer(), "limit": integer(1, 200), "expect_count": integer(), "expected_digest": SHA},
         "session_id layer", {"result": OBJECT}),
    tool("geometry_edit", "Preview a typed change on a digest-bound target, then apply only the verified preview_id. Discover geometry.preview@1 for change fields.",
         {**COMMAND, "stage": choices("preview", "apply"), "target": OBJECT, "change": OBJECT, "preview_id": ID},
         "stage session_id command_id", {"result": OBJECT}, MUTATE),
    tool("viewport", "Capture actual native pixels or set a documented view. Discover viewport.set@1 for view options.",
         {**COMMAND, "stage": choices("capture", "set"), "layer": string(), "expected_digest": SHA, "view": OBJECT},
         "stage session_id command_id", {"result": OBJECT}, MUTATE),
    tool("operation_run", "Run a versioned operation with a durable idempotency key. Reconcile its original ID if the result is uncertain.",
         {"op_id": string(), "arguments": OBJECT, "idempotency_key": IDEMPOTENCY_KEY, "workspace_generation": integer()},
         "op_id arguments idempotency_key", OPERATION_OUTPUT, MUTATE),
    tool("operation_status", "Get or reconcile the same operation ID, request cancellation, or answer its current user prompt.",
         {"operation_id": OPERATION_ID, "action": choices("get", "reconcile", "cancel", "submit_input"),
          "reason": string(2000), "question_id": OPERATION_ID, "answers": OBJECT, "expected_revision": integer()},
         "operation_id", OPERATION_OUTPUT, REPLAY),
    tool("ir_run", "Run mining IR v2.1 or documented SCL. Discover mining.ir.run@2 or native.scl@1.",
         {**COMMAND, "session_id": UI_SESSION, "program": {**ARRAY, "minItems": 1, "maxItems": 100, "items": OBJECT},
          "sources": {**ARRAY, "minItems": 1, "maxItems": 20, "items": OBJECT}, "expected_targets": ARRAY,
          "idempotency_key": IDEMPOTENCY_KEY, "ir": OBJECT, "workspace_generation": integer()},
         "", OPERATION_OUTPUT, MUTATE),
    tool("ui_observe", "Observe an owned window with semantic controls. Optionally request a delta from base_revision.",
         {**UI_TARGET, "query": string(256), "base_revision": integer(1)}, "session_id",
         {"observation_revision": integer(1), "mode": choices("full", "delta"), "nodes": ARRAY}, WRITE),
    tool("ui_act", "Apply one allowed action to an observed ref. A revision is valid for at most one action.",
         {"session_id": UI_SESSION, "ref": string(24), "action": choices("invoke", "set_text", "select", "close_window"),
          "observation_revision": integer(1), "value": {}}, "session_id ref action observation_revision",
         {"command": string(), "receipt": OBJECT}, MUTATE),
    tool("ui_capture", "Capture pixels from one owned window. This creates a PNG and does not create action refs.",
         UI_TARGET, "session_id", {"capture": OBJECT}, WRITE),
    tool("ui_release", "Release the idle semantic UI lease after reconciling pending work.",
         {"session_id": UI_SESSION, "observation_revision": integer(1)}, "session_id", {"receipt": OBJECT}, REPLAY),
    tool("workflow_dag", "Plan, submit or inspect a typed workspace DAG by task_id. Discover workflow.plan@1 for step fields.",
         {"stage": choices("plan", "submit", "status"), "task_id": ID,
          "steps": {"type": "array", "minItems": 1, "maxItems": 30, "items": OBJECT}},
         "stage task_id", {"result": OBJECT}, MUTATE),
    tool("audit_deliver", "Publish an immutable geo-icd/v1 manifest under runs/, or verify a GIS import receipt.",
         {"action": choices("export", "validate_receipt"), "manifest_path": PATH, "manifest_sha256": SHA,
          "spatial_reference": OBJECT, "atomic_units": {"type": "array", "minItems": 1},
          "missing_evidence": {"type": "array", "items": string(2000)}, "receipt": OBJECT,
          "execution_mode": choices("NATIVE_SURPAC", geo_icd.OFFLINE_SCOPE), "needs_reprojection": BOOLEAN,
          "needs_measurement": BOOLEAN, "reopened_files": OBJECT},
         "action manifest_path", {"result": OBJECT}, REPLAY),
)
CORE_BY_NAME = {item.name: item for item in CORE_TOOLS}
CORE_VALIDATORS = {name: Draft202012Validator(item.inputSchema) for name, item in CORE_BY_NAME.items()}


# IDs are public and versioned. Descriptions and argument schemas come from the
# current typed implementations, so discovery and dispatch share one contract.
OPERATION_ROUTES = (
    ("deposit.qaqc@1", "surpac_inspect_deposit", None),
    ("deposit.composite@1", "surpac_plan_deposit_model", None),
    ("deposit.estimate@1", "surpac_submit_deposit_model", "surpac_get_deposit_job"),
    ("deposit.report@1", "surpac_write_deposit_report", None),
    ("deposit.validate@1", "surpac_validate_deposit_estimate", None),
    ("deposit.report_blocks@1", "surpac_report_blocks", None),
    ("intake.inspect@1", "intake_inspect", None),
    ("intake.normalize@1", "intake_normalize", None),
    ("geometry.preview@1", "surpac_preview_change", "surpac_get_command"),
    ("geometry.apply@1", "surpac_apply_change", "surpac_get_command"),
    ("geometry.build_surface@1", "surpac_build_surface", "surpac_get_command"),
    ("geometry.load@1", "surpac_load_artifact", "surpac_get_command"),
    ("geometry.mesh_inspect@1", "surpac_inspect_mesh_artifact", "surpac_get_command"),
    ("viewport.set@1", "surpac_set_view", "surpac_get_command"),
    ("viewport.vertices@1", "surpac_query_view_vertices", None),
    ("workspace.save@1", "surpac_save_copy", "surpac_get_command"),
    ("workspace.restore@1", "surpac_restore_checkpoint", "surpac_get_command"),
    ("workflow.plan@1", "surpac_plan_task", None),
    ("workflow.submit@1", "surpac_submit_task", "surpac_get_task"),
    ("survey.adjust@1", "surpac_prepare_survey_adjustment", "surpac_get_command"),
    ("survey.measure@1", "surpac_measure_xyz", None),
    ("native.function_catalog@1", "surpac_function_catalog", None),
    ("native.function_open@1", "surpac_function_open", "surpac_function_get"),
    ("native.app_catalog@1", "surpac_app_catalog", None),
    ("native.app_call@1", "surpac_app_call", "surpac_function_get"),
    ("native.scl@1", "surpac_scl_call", "surpac_function_get"),
)


def operation_schema(native_tool):
    schema = native_tool.parameters
    if set(schema.get("properties", {})) != {"params"}:
        return deepcopy(schema), False
    parameter = schema["properties"]["params"]
    definitions = schema.get("$defs", {})
    reference = parameter.get("$ref")
    unwrapped = deepcopy(definitions[reference.rsplit("/", 1)[-1]] if reference else parameter)
    if definitions:
        unwrapped["$defs"] = deepcopy(definitions)
    return unwrapped, True


def build_registry(manager, *, profile="core"):
    operations = []
    for op_id, name, status_tool in OPERATION_ROUTES:
        native_tool = manager.get_tool(name)
        if native_tool is None:
            continue
        schema, wrapped = operation_schema(native_tool)
        effects = () if native_tool.annotations.readOnlyHint else (
            "May write receipts or change the owned work copy as described.",
        )
        pitfalls = () if status_tool is None else ("Reconcile the original ID before retrying a write.",)
        level = EnvelopeLevel.L2_COMPILED_IR if op_id == "native.scl@1" else EnvelopeLevel.L1_FULL_NATIVE
        operations.append(OperationSpec(op_id, op_id.split(".", 1)[0], native_tool.description, schema,
                                        effects, pitfalls, name, level, wrapped, status_tool))
    return OperationRegistry([*operations, *phase2_operations(), *phase3_operations(profile)])


def stage_parameters(args, selector, required, optional=(), shared=()):
    required = set(required)
    requested = set(args) - {selector, *shared}
    if not required <= requested or requested - required - set(optional):
        fields = ", ".join(sorted(required)) or "no additional fields"
        raise OperationRejected("SURPAC_E422_STAGE_ARGUMENTS", f"This {selector} requires {fields}.")
    return {key: value for key, value in args.items() if key != selector}


def validate_qaqc(args):
    conventions = args.get("conventions")
    if (not isinstance(conventions, dict) or conventions.get("length_unit") not in ("m", "ft")
            or not args.get("element_units")):
        raise OperationRejected("SURPAC_E422_UNITS_REQUIRED", "Supply sourced length and grade units before QAQC.")


def inspect_deposit_csv(root, args):
    """Check typed CSV inputs before a profile or native request is created."""
    for table in args["tables"].values():
        path = (root / table["path"]).resolve()
        if not path.is_relative_to(root) or path.suffix.lower() != ".csv":
            raise OperationRejected("SURPAC_E422_ARTIFACT_PATH", "Use a project-local staged CSV file.")
        try:
            with path.open(encoding="utf-8-sig", newline="") as stream:
                for row in csv.reader(stream, strict=True):
                    # The input is a typed table. A comment record has no data role.
                    if row and row[0].lstrip().startswith("#"):
                        raise OperationRejected("SURPAC_E422_UNTRUSTED_CSV_COMMENT",
                                                "Remove comment records from the typed CSV working copy.")
        except (OSError, UnicodeError, csv.Error) as issue:
            raise OperationRejected("SURPAC_E422_CSV_INPUT", "A selected CSV could not be read as UTF-8 tabular data.") from issue


def native_payload(reply):
    if reply.structuredContent is not None:
        return reply.structuredContent
    for part in reply.content:
        if part.type == "text":
            try:
                parsed = json.loads(part.text)
            except ValueError:
                continue
            if isinstance(parsed, dict):
                return parsed
    return {}


def dispatch_outcome(reply, *, asynchronous=False):
    value = native_payload(reply)
    state = value.get("state", value.get("status"))
    commit_state = value.get("commit_state")
    if reply.isError or not value or commit_state in IN_FLIGHT or state in (
        "RUNNING", "LAUNCHING", "SUBMITTED", "DISPATCHING", "UNKNOWN", "OUTCOME_UNKNOWN",
        "UNKNOWN_REQUIRES_RECONCILIATION", "PENDING", "BLOCKED", "NATIVE_LEASE_HELD", "LAUNCH_UNKNOWN",
    ):
        return DispatchResult(OUTCOME_UNKNOWN, value, code="SURPAC_E202_OUTCOME_UNKNOWN",
                              cause="Read the recorded status before retrying this operation.")
    if commit_state == NOT_SUBMITTED or state in ("NOT_SUBMITTED", "REJECTED", "REJECTED_BEFORE_NATIVE", "NOT_FOUND"):
        return DispatchResult(NOT_SUBMITTED, value, code="SURPAC_E422_NATIVE_REJECTED")
    if state in ("FAILED", "VERIFICATION_FAILED", "QUARANTINED", "CANCELLED", "RETURNED_ERROR_OR_CANCELLED"):
        return DispatchResult(QUARANTINED, value, code="SURPAC_E203_NATIVE_VERIFICATION")
    if commit_state == VERIFIED_PARTIAL or state in (
        "AWAITING_USER", "WINDOW_SELECTION_REQUIRED", "VALUE_REVIEW_REQUIRED", "INTERACTIVE", "RETURNED_OK",
        "RECONCILED_SESSION_ENDED_PARTIAL_PRESERVED", "RECONCILED_PARTIAL_PRESERVED",
    ):
        return DispatchResult(VERIFIED_PARTIAL, value, code="SURPAC_I_NATIVE_REVIEW")
    if asynchronous and state not in ("SUCCEEDED", "COMMITTED", "COMPLETED", "VERIFIED_PARTIAL"):
        return DispatchResult(OUTCOME_UNKNOWN, value, code="SURPAC_E202_OUTCOME_UNKNOWN",
                              cause="The original call has no verified terminal receipt yet.")
    return DispatchResult(VERIFIED_PARTIAL if state == "VERIFIED_PARTIAL" else COMMITTED, value)


def success(**fields):
    return dict(make_diagnostic("SURPAC_OK", "Completed.", ok=True, effect_state=EffectState.COMMITTED), **fields)


def rejection(issue):
    return make_diagnostic(issue.code, issue.cause, evidence_ref=issue.evidence_ref,
                           remediation_steps=issue.remediation_steps)


class CoreTools:
    def __init__(self, agent, registry, phase2=None):
        self.agent = agent
        self.registry = registry
        self.phase2 = Phase2Tools(agent, phase2)

    async def call(self, name, args):
        error = next(CORE_VALIDATORS[name].iter_errors(args), None)
        if error:
            location = ".".join(map(str, error.absolute_path)) or "arguments"
            raise OperationRejected("SURPAC_E422_TOOL_ARGUMENTS", f"Check {location} against the tool's {error.validator} constraint.")
        handler = getattr(self, name.removeprefix("surpac_"))
        properties = CORE_BY_NAME[name].inputSchema["properties"]
        args = {key: int(value) if properties[key].get("type") == "integer" else value for key, value in args.items()}
        reply = await handler(**args)
        if isinstance(reply, dict):
            return result(reply, error=not reply["ok"])
        return reply

    async def forward(self, name, args, *, preflight=None, writes=False):
        if preflight and (blocked := self.agent.twins.get(args["session_id"]).preflight_check(preflight)):
            return blocked
        wrapped = {"params": args} if args else {}
        self.agent.validate_native_args(name, wrapped)
        try:
            reply = await self.agent.native_call(name, wrapped)
        except OperationRejected:
            raise
        except (ToolError, OSError, RuntimeError, ValueError):
            code = "SURPAC_E202_OUTCOME_UNKNOWN" if writes else "SURPAC_E410_NATIVE_UNAVAILABLE"
            return make_diagnostic(code, "Inspect the original native handle or the requested source.",
                                   effect_state=EffectState.OUTCOME_UNKNOWN if writes else EffectState.REJECTED_BEFORE_NATIVE)
        outcome = dispatch_outcome(reply)
        if outcome.state == COMMITTED:
            data = success(result=outcome.result)
        else:
            effect = {NOT_SUBMITTED: EffectState.REJECTED_BEFORE_NATIVE,
                      VERIFIED_PARTIAL: EffectState.VERIFIED_PARTIAL}.get(outcome.state, EffectState.OUTCOME_UNKNOWN)
            data = dict(make_diagnostic(outcome.code, outcome.cause or outcome.state,
                                        ok=outcome.state == VERIFIED_PARTIAL, effect_state=effect), result=outcome.result)
        response = result(data, error=not data["ok"])
        return response.model_copy(update={"content": [*response.content, *(part for part in reply.content if part.type != "text")]})

    async def system_status(self):
        return success(profile=self.agent.profile, tool_count=len(await self.agent.list_tools()), execution=self.agent.status())

    async def discover(self, **args):
        return success(**self.registry.discover(**args))

    async def describe_operation(self, op_id):
        operation = self.registry.get(op_id).describe()
        operation['vendor_errata'] = default_firewall().describe(op_id) if op_id in NATIVE_ENTRY_POINTS else []
        return success(operation=operation)

    async def help_read(self, **args):
        if set(args) <= {"query", "limit"} and "query" in args:
            return await self.forward("surpac_help_search", args)
        if "document_id" in args and not {"query", "limit"} & args.keys():
            return await self.forward("surpac_help_read", args)
        raise OperationRejected("SURPAC_E422_STAGE_ARGUMENTS", "Supply query for search, or document_id for reading.")

    async def stage_artifacts(self, batch_id, files=None, dtm_path=None):
        if (files is None) == (dtm_path is None):
            raise OperationRejected("SURPAC_E422_STAGE_ARGUMENTS", "Supply files or dtm_path.")
        catalog = self.agent.catalog
        try:
            if files is not None:
                args = catalog.StageInput(batch_id=batch_id, files=files)
                value = await asyncio.to_thread(catalog.stage_files, args, self.agent.root)
            else:
                args = catalog.MeshPairStageInput(batch_id=batch_id, dtm_path=dtm_path)
                value = await asyncio.to_thread(catalog.stage_mesh_pair, args, self.agent.root)
        except ValidationError as issue:
            raise OperationRejected("SURPAC_E422_TOOL_ARGUMENTS", "Check the selected batch ID and file roles.") from issue
        except (ValueError, OSError):
            return make_diagnostic("SURPAC_E202_OUTCOME_UNKNOWN", "Inspect the original batch before retrying staging.",
                                   effect_state=EffectState.OUTCOME_UNKNOWN)
        return success(result=value)

    async def inspect_artifact(self, artifact, expected_sha256=None):
        if expected_sha256 is not None:
            await asyncio.to_thread(geo_icd.verify_artifact, self.agent.root, artifact, expected_sha256)
        catalog = self.agent.catalog
        try:
            value = await asyncio.to_thread(catalog.artifact_info, catalog.ArtifactInfoInput(artifact=artifact), self.agent.root)
        except (OSError, ValueError) as issue:
            raise OperationRejected("SURPAC_E410_ARTIFACT_UNAVAILABLE", "Select an existing project artifact under runs/ or deliverables/.") from issue
        if expected_sha256 is not None and value["sha256"] != expected_sha256:
            raise OperationRejected(geo_icd.SHA_MISMATCH, "Artifact changed during inspection.", evidence_ref=artifact)
        return success(result=value)

    async def session_manage(self, **args):
        action = args["action"]
        routes = {"list": ("surpac_list_sessions", ()), "connect": ("surpac_connect_session", ("pid",)),
                  "open": ("surpac_open_work_copy", ("run_id", "artifact")),
                  "state": ("surpac_get_session_state", ("session_id",)), "twin": (None, ("session_id",))}
        name, required = routes[action]
        params = stage_parameters(args, "action", required, ("since_revision",) if action == "twin" else ())
        if action == "twin":
            twin = self.agent.twins.get(params["session_id"])
            return success(result=twin.delta(params.get("since_revision")))
        return await self.forward(name, params, writes=action in ("connect", "open"))

    async def workspace_checkpoint(self, **args):
        save = args["action"] == "save"
        params = stage_parameters(args, "action", ("target",) if save else ("checkpoint_id",), shared=COMMAND)
        return await self.forward("surpac_save_copy" if save else "surpac_restore_checkpoint", params,
                                  preflight="native_save", writes=True)

    async def geometry_query(self, **args):
        return await self.forward("surpac_query_geometry", args, preflight="geometry_query")

    async def geometry_edit(self, **args):
        preview = args["stage"] == "preview"
        params = stage_parameters(args, "stage", ("target", "change") if preview else ("preview_id",), shared=COMMAND)
        return await self.forward("surpac_preview_change" if preview else "surpac_apply_change", params,
                                  preflight="geometry_edit", writes=True)

    async def viewport(self, **args):
        capture = args["stage"] == "capture"
        params = stage_parameters(args, "stage", () if capture else ("view",),
                                  ("layer", "expected_digest") if capture else (), shared=COMMAND)
        if not capture:
            view = params.pop("view")
            if COMMAND.keys() & view.keys():
                raise OperationRejected("SURPAC_E422_STAGE_ARGUMENTS", "Supply session_id and command_id at the top level.")
            params.update(view)
        return await self.forward("surpac_capture_view" if capture else "surpac_set_view", params,
                                  preflight="geometry_read", writes=True)

    @staticmethod
    def _operation_view(record):
        return dict(public_record(record), task=to_sep2663_task(record))

    async def operation_run(self, op_id, arguments, idempotency_key, workspace_generation=None):
        if op_id == "deposit.qaqc@1":
            validate_qaqc(arguments)
        elif op_id == DRILL_GEOMETRY:
            self.registry.get(op_id)
            from surpac_bridge.drill_pattern_geometry import reject_explosive_geometry_inputs

            reject_explosive_geometry_inputs(arguments)
        spec, params = self.registry.prepare(op_id, arguments)
        if spec.tool_name == PHASE3_ROUTE:
            if workspace_generation not in (None, 0):
                raise OperationRejected("SURPAC_E412_WORKSPACE_GENERATION", "Offline calculations use generation zero.")
            computed = await run_phase3(op_id, params, self.agent.root)
            return dict(make_diagnostic("SURPAC_OK", "Completed offline calculation.", phase="completed",
                                        envelope_level=spec.envelope_level, ok=True, effect_state=EffectState.COMMITTED,
                                        active_protections=("validated_arguments", "no_native_dispatch")), result=computed)
        phase2 = self.phase2.handles(spec)
        warnings = ()
        if not phase2:
            self.agent.validate_native_args(spec.tool_name, params)
            if op_id in NATIVE_ENTRY_POINTS:
                warnings = default_firewall().preflight(op_id, arguments)
        session_id = arguments.get("session_id")
        twin = self.agent.twins.get(session_id) if session_id else None
        generation = twin.generation if twin else (0 if phase2 else workspace_generation or 0)
        if workspace_generation is not None and workspace_generation != generation:
            raise OperationRejected("SURPAC_E412_WORKSPACE_GENERATION", "Read the current session generation and reconcile existing IDs.")
        compiled = None
        intent = arguments
        if op_id == MINING_RUN:
            compiled = self.phase2.compile(arguments['ir'], principal=LOCAL_PRINCIPAL,
                                           generation=generation, session_id=session_id)
            if compiled.dry_run:
                return read_reply(compiled.effect_plan())
            # Never persist capability tokens or server-bound recipe data in the ledger.
            intent = dict(plan_sha256=compiled.sha256, session_id=session_id)
        elif phase2:
            if not self.phase2.writes_ledger(op_id):
                return read_reply(await self.phase2.read_or_issue(op_id, params, generation=generation,
                                                                 principal=LOCAL_PRINCIPAL))
        else:
            await self.agent.preflight_native(spec.tool_name, params)
        try:
            meta = self.agent.get_context().request_context.meta
        except ValueError:
            meta = None
        trace = extract_trace_context(meta.model_dump(exclude_none=True) if meta is not None else None)
        try:
            record = self.agent.ledger.reserve(LOCAL_PRINCIPAL, op_id, intent, idempotency_key, generation,
                                               spec.envelope_level, trace_context=trace)
        except OperationRejected:
            raise
        except ValueError as issue:
            raise OperationRejected("SURPAC_E422_OPERATION_ARGUMENTS", "The intent must contain finite JSON values.") from issue
        if record["reused"]:
            return self._operation_view(record)
        return await self._execute(record, spec, params, compiled=compiled, warnings=warnings)

    async def _execute(self, record, spec, params, *, compiled=None, warnings=()):
        observability = self.agent.native_observability
        phases = observability.phases(record.get("trace_context")) if observability else nullcontext(nullcontext)
        with phases as phase:
            return await self._dispatch_record(record, spec, params, phase, compiled=compiled, warnings=warnings)

    async def _dispatch_record(self, record, spec, params, phase, *, compiled, warnings):
        ledger = self.agent.ledger
        operation_id = record["operation_id"]
        session_id = record["args"].get("session_id")
        if session_id and spec.group in {"geometry", "workspace", "viewport"}:
            with phase("identity_check"):
                blocker = self.agent.twins.get(session_id).preflight_check("geometry_read")
            if blocker:
                detail = blocker["diagnostic"]
                issue = OperationRejected(detail["code"], detail["cause"], evidence_ref=detail["evidence_ref"],
                                          remediation_steps=detail["remediation_steps"])
                return self._operation_view(ledger.record_preflight(operation_id, issue, expected_revision=record["revision"]))
        with phase("queue"):
            claimed = ledger.begin_dispatch(operation_id, expected_revision=record["revision"])
        if claimed is None:
            return self._operation_view(ledger.get(operation_id))
        try:
            if compiled is not None:
                outcome = await self.phase2.run(compiled, operation_id)
            elif self.phase2.handles(spec):
                outcome = await asyncio.to_thread(self.phase2.export_snapshot, params, operation_id)
            else:
                with phase("native_call"):
                    observability = self.agent.native_observability
                    if observability is None:
                        reply = await self.agent.native_call(spec.tool_name, params)
                    else:
                        reply = await observability.dispatch(lambda: self.agent.native_call(spec.tool_name, params))
                outcome = dispatch_outcome(reply, asynchronous=spec.op_id == "deposit.estimate@1")
                if warnings:
                    outcome.result["vendor_errata"] = warnings
        except asyncio.CancelledError:
            with phase("receipt_persist"):
                ledger.finish(operation_id, unknown_outcome())
            raise
        except OperationRejected as issue:
            outcome = DispatchResult(NOT_SUBMITTED, {}, issue.evidence_ref, issue.code, issue.cause)
        except Exception:
            outcome = unknown_outcome()
        with phase("receipt_persist"):
            return self._operation_view(dict(ledger.finish(operation_id, outcome), reused=False))

    async def operation_status(self, operation_id, action="get", **args):
        ledger = self.agent.ledger
        if action == "cancel" and set(args) <= {"reason"}:
            record = ledger.request_cancel(operation_id, args.get("reason", ""))
        elif action == "submit_input" and set(args) == {"question_id", "answers", "expected_revision"}:
            prior = ledger.get(operation_id)
            if self.phase2.handles(self.registry.get(prior["op_id"])):
                raise OperationRejected("SURPAC_E422_STAGE_ARGUMENTS", "This Phase 2 operation has no input prompt.")
            spec, params = self.registry.prepare(prior["op_id"], prior["args"])
            warnings = default_firewall().preflight(spec.op_id, prior["args"]) if spec.op_id in NATIVE_ENTRY_POINTS else ()
            record = ledger.submit_user_input(operation_id, **args)
            return await self._execute(record, spec, params, warnings=warnings)
        elif action in ("get", "reconcile") and not args:
            record = ledger.get(operation_id)
            if action == "reconcile" and record["state"] in IN_FLIGHT:
                record = await self._reconcile(record)
        else:
            raise OperationRejected("SURPAC_E422_STAGE_ARGUMENTS", "Supply only fields belonging to the selected status action.")
        return self._operation_view(record)

    async def _reconcile(self, record):
        observability = self.agent.native_observability
        phases = observability.phases(record.get("trace_context")) if observability else nullcontext(nullcontext)
        with phases as phase:
            return await self._verify_record(record, phase)

    async def _verify_record(self, record, phase):
        spec = self.registry.get(record["op_id"])
        if spec.status_tool is None:
            return record
        status_model = self.agent.catalog.mcp._tool_manager.get_tool(spec.status_tool)
        if status_model is None:
            return record
        schema, wrapped = operation_schema(status_model)
        status_args = {key: record["args"][key] for key in schema["required"]}
        try:
            with phase("independent_verify"):
                reply = await self.agent.native_call(spec.status_tool, {"params": status_args} if wrapped else status_args)
                observation = dispatch_outcome(reply, asynchronous=True)
        except (OSError, ToolError, RuntimeError, ValueError):
            return self.agent.ledger.get(record["operation_id"])
        if observation.state not in (COMMITTED, VERIFIED_PARTIAL, QUARANTINED):
            return self.agent.ledger.get(record["operation_id"])
        # The deposit job exposes its plan pin. A reused run ID with another
        # plan cannot establish the outcome of this operation.
        pins = {key: record["args"][key] for key in (*status_args, "plan_sha256") if key in record["args"]}
        if any(observation.result.get(key) != value for key, value in pins.items()):
            return self.agent.ledger.get(record["operation_id"])
        with phase("receipt_persist"):
            return self.agent.ledger.finish(record["operation_id"], observation, expected_revision=record["revision"])

    async def ir_run(self, idempotency_key=None, workspace_generation=None, **args):
        if "ir" in args:
            if args.keys() - {"ir", "session_id"} or idempotency_key is None and args["ir"].get("dry_run") is not True:
                raise OperationRejected("SURPAC_E422_TOOL_ARGUMENTS", "Supply ir, an idempotency key for live execution and an optional session_id.")
            return await self.operation_run(MINING_RUN, args, idempotency_key, workspace_generation)
        if idempotency_key is None or not {"session_id", "command_id", "program", "sources"} <= args.keys():
            raise OperationRejected("SURPAC_E422_TOOL_ARGUMENTS", "Supply session_id, command_id, program, sources and idempotency_key for SCL.")
        return await self.operation_run("native.scl@1", args, idempotency_key, workspace_generation)

    async def ui_observe(self, **args):
        return await asyncio.to_thread(self.agent.ui.observe, **args)

    async def ui_act(self, **args):
        return await asyncio.to_thread(self.agent.ui.act, **args)

    async def ui_capture(self, **args):
        reply = await asyncio.to_thread(self.agent.ui.capture, **args)
        if not reply["ok"]:
            return reply
        image = reply["capture"]["image"]
        try:
            _, pixels = await asyncio.to_thread(read_png, self.agent.root, image["artifact"], image["sha256"])
        except (ValueError, OSError):
            return make_diagnostic("SURPAC_E410_ARTIFACT_UNAVAILABLE", "The captured PNG could not be verified.",
                                   envelope_level=EnvelopeLevel.L3_SUPERVISED_UI, effect_state=EffectState.VERIFIED_PARTIAL)
        wrapped = result(reply)
        return wrapped.model_copy(update={"content": [*wrapped.content, Image(data=pixels, format="png").to_image_content()]})

    async def ui_release(self, **args):
        return await asyncio.to_thread(self.agent.ui.release, **args)

    async def workflow_dag(self, **args):
        stage = args["stage"]
        params = stage_parameters(args, "stage", ("steps",) if stage == "plan" else (), shared=("task_id",))
        route = {"plan": "surpac_plan_task", "submit": "surpac_submit_task", "status": "surpac_get_task"}[stage]
        return await self.forward(route, params, writes=stage != "status")

    async def audit_deliver(self, **args):
        action = args["action"]
        export = action == "export"
        fields = stage_parameters(args, "action",
                                  ("spatial_reference", "atomic_units", "missing_evidence", "execution_mode") if export
                                  else ("manifest_sha256", "receipt"),
                                  () if export else ("needs_reprojection", "needs_measurement", "reopened_files"),
                                  shared=("manifest_path",))
        path = fields.pop("manifest_path")
        if export:
            parts = PurePosixPath(path).parts
            if not parts or parts[0] != "runs" or PurePosixPath(path).suffix != ".json":
                raise OperationRejected("SURPAC_E422_ARTIFACT_PATH", "Publish a new manifest JSON under runs/.")
            try:
                value = await asyncio.to_thread(geo_icd.write_manifest, self.agent.root, path, **fields)
            except ValidationError as issue:
                raise geo_icd.contract_error(issue) from issue
        else:
            value = await asyncio.to_thread(geo_icd.validate_consumer_receipt, self.agent.root, path, **fields)
            if value["status"] == "rejected":
                code = next((reason for reason in value["rejection_reasons"] if reason.startswith("SURPAC_E")),
                            "SURPAC_E422_GIS_RECEIPT_REJECTED")
                return dict(make_diagnostic(code, "The GIS receipt was rejected.", evidence_ref=path), result=value)
        return success(result=value)
