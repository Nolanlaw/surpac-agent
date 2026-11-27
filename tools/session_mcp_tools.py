"""Typed Companion tools on the existing project MCP process."""
from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
import sys
from typing import Annotated, Literal

from mcp.types import ToolAnnotations
from mcp.server.fastmcp.exceptions import ToolError
from pydantic import BaseModel, ConfigDict, Field, model_validator

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from surpac_bridge.datasets import write_json
from surpac_bridge.native import identifier
from surpac_bridge.project_tasks import ProjectTaskStore
from surpac_bridge.native_session_core import NativeSessionCore, public_result as _public
from surpac_bridge.session_commands import (
    read_native_string,
    write_native_string,
    verify_geometry,
    geometry_digest,
    build_drawing_rows,
)

Id = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}$")]
Layer = Annotated[str, Field(min_length=1, max_length=120)]
Coordinate = Annotated[float, Field(allow_inf_nan=False)]
DescriptionKey = Annotated[str, Field(pattern=r"^d(?:[4-9]|[1-9][0-9]|100)$")]


class StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class DescriptionInput(StrictInput):
    d1: str = Field(default="", max_length=512)
    d2: str = Field(default="", max_length=512)
    d3: str = Field(default="", max_length=512)
    additional_descriptions: dict[DescriptionKey, str] = Field(default_factory=dict,
        max_length=97, description="Explicit D4-D100 values, e.g. {d50: label, d100: final}. Total native description limit still applies; these are not inferred observations.")


class SessionInput(StrictInput):
    session_id: Id


class CommandInput(SessionInput):
    command_id: Id


class ConnectInput(StrictInput):
    pid: int = Field(gt=0)


class OpenCopyInput(StrictInput):
    run_id: Id
    artifact: str = Field(min_length=1, max_length=512,
                          description="Existing ASCII STR under this project's runs/ or deliverables/. Copied byte-for-byte into a new owned Surpac 2020 session.")


class ObjectRef(SessionInput):
    layer: Layer
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")


class ContourSpec(StrictInput):
    min_z: Coordinate
    max_z: Coordinate
    interval_m: Coordinate = Field(gt=0)

    @model_validator(mode="after")
    def check_levels(self):
        from surpac_bridge.surface import contour_levels
        contour_levels(self.min_z,self.max_z,self.interval_m)
        return self


class SurfaceInput(CommandInput):
    target: ObjectRef
    coordinate_convention: Literal["LOCAL_METRE_XYZ"]
    breaklines: bool
    check_distance_m: Coordinate = Field(ge=.0005, le=.02,
        description="Explicit native common-point check distance, metres. Surpac2020 supports 0.0005–0.02; near-duplicate inputs are refused before native merging.")
    contours: ContourSpec | None = None


class ObjectInput(SessionInput):
    layer: Layer


class MoveChange(StrictInput):
    operation: Literal["move_point"]
    string_id: int = Field(ge=1)
    segment_index: int = Field(ge=0)
    point_index: int = Field(ge=0)
    x: Coordinate
    y: Coordinate
    z: Coordinate


class ViewDragChange(StrictInput):
    operation: Literal["drag_point_in_view", "drag_segment_in_view"]
    string_id: int = Field(ge=1)
    segment_index: int = Field(ge=0)
    point_index: int = Field(ge=0)
    capture_command_id: Id
    expected_image_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    end_pixel: list[Coordinate] = Field(min_length=2, max_length=2)
    constraint: Literal["VIEW_PLANE", "X", "Y", "Z", "XY", "YZ", "XZ"] = "VIEW_PLANE"


class ExtendChange(StrictInput):
    operation: Literal["extend_open_segment"]
    string_id: int = Field(ge=1)
    segment_index: int = Field(ge=0)
    endpoint: Literal["end"]
    direction: Literal["east"]
    distance: float = Field(gt=0, allow_inf_nan=False)
    coordinate_convention: Literal["X_E_Y_N_Z_UP_M"]
    section_constrained: Literal[False] = False


class TranslateChange(StrictInput):
    operation: Literal["translate_segment"]
    string_id: int = Field(ge=1)
    segment_index: int = Field(ge=0)
    dx: float = Field(allow_inf_nan=False)
    dy: float = Field(allow_inf_nan=False)
    dz: float = Field(allow_inf_nan=False)
    coordinate_convention: Literal["LOCAL_METRE_XYZ"]
    section_constrained: Literal[False] = False


class RotateChange(StrictInput):
    operation: Literal["rotate_segment"]
    string_id: int = Field(ge=1)
    segment_index: int = Field(ge=0)
    axis: Literal["X", "Y", "Z"]
    angle_degrees: float = Field(allow_inf_nan=False)
    pivot_x: float = Field(allow_inf_nan=False)
    pivot_y: float = Field(allow_inf_nan=False)
    pivot_z: float = Field(allow_inf_nan=False)
    coordinate_convention: Literal["LOCAL_METRE_XYZ"]
    section_constrained: Literal[False] = False


class ReverseChange(StrictInput):
    operation: Literal["reverse_segment"]
    string_id: int = Field(ge=1)
    segment_index: int = Field(ge=0)


class InsertPointChange(DescriptionInput):
    operation: Literal["insert_point"]
    string_id: int = Field(ge=1)
    segment_index: int = Field(ge=0)
    point_index: int = Field(ge=0)
    position: Literal["before", "after"] = "after"
    x: Coordinate
    y: Coordinate
    z: Coordinate


class RemovePointChange(StrictInput):
    operation: Literal["remove_point"]
    string_id: int = Field(ge=1)
    segment_index: int = Field(ge=0)
    point_index: int = Field(ge=0)


class DrawingPointInput(DescriptionInput):
    string_id: int = Field(default=1, ge=1)
    segment_index: int = Field(default=0, ge=0)
    point_index: int | None = Field(default=None, ge=0)
    x: Coordinate
    y: Coordinate
    z: Coordinate


class DrawingPolylineInput(DescriptionInput):
    string_id: int = Field(default=1, ge=1)
    segment_index: int = Field(default=0, ge=0)
    points: list[list[float]] = Field(min_length=1)
    closed: bool = False


class CreateDrawingInput(StrictInput):
    run_id: Id
    geometry_label: Literal["USER_SUPPLIED_GEOMETRY", "SYNTHETIC"] = "USER_SUPPLIED_GEOMETRY"
    polylines: list[DrawingPolylineInput] | None = None
    points: list[DrawingPointInput] | None = None
    coordinate_convention: Literal["LOCAL_METRE_XYZ"]


class RestoreDescriptionsChange(StrictInput):
    operation: Literal["restore_descriptions"]
    source: ObjectRef = Field(description="Fresh native source for D1-D100. Restores only when all ordered point identities and XYZ match within0.001 project units; no nearest-neighbour matching or invented attributes. Creates a new preview; original CAD import and source remain.")


class PreviewInput(CommandInput):
    target: ObjectRef
    change: Annotated[
        MoveChange | ViewDragChange | ExtendChange | TranslateChange | RotateChange | ReverseChange | InsertPointChange | RemovePointChange | RestoreDescriptionsChange,
        Field(discriminator="operation"),
    ]


class ApplyInput(CommandInput):
    preview_id: Id


class RestoreInput(CommandInput):
    checkpoint_id: Id


class SaveInput(CommandInput):
    target: ObjectRef


class ViewInput(CommandInput):
    action: Literal["display", "camera"]
    layer: Layer | None = None
    visibility: Literal["on", "off"] | None = None
    facevisibility: Literal["on", "off"] | None = None
    edgevisibility: Literal["on", "off"] | None = None
    preset: Literal["get", "zoom_all", "zoom_in", "zoom_out", "orbit_up", "orbit_down", "orbit_left", "orbit_right",
                    "plan", "section", "long_section", "roll_left", "roll_right", "reset_view", "set_frame", "configure"] = "get"
    role: Literal["reference", "candidate", "drillholes", "ore"] | None = None
    make_active: bool = False
    camera_position: list[Coordinate] | None = Field(default=None, min_length=3, max_length=3)
    target_position: list[Coordinate] | None = Field(default=None, min_length=3, max_length=3)
    up_vector: list[Coordinate] | None = Field(default=None, min_length=3, max_length=3)
    projection: Literal["orthographic", "perspective"] | None = None
    rotation_degrees: Coordinate | None = Field(default=None, gt=0, le=360)

    @model_validator(mode="after")
    def validate_camera(self):
        frame = (self.camera_position, self.target_position, self.up_vector)
        settings = any(v is not None for v in frame) or self.projection is not None or self.rotation_degrees is not None
        if self.action == "display" and (settings or self.preset != "get"):
            raise ValueError("Display actions do not accept camera settings")
        if self.action == "camera":
            if self.preset == "get" and settings:
                raise ValueError("Camera get is read-only; use configure or set_frame")
            if self.preset == "configure" and not settings:
                raise ValueError("Configure needs a projection or rotation increment")
            if self.preset == "set_frame":
                if any(v is None for v in frame):
                    raise ValueError("set_frame requires camera_position, target_position and up_vector")
                direction = [b - a for a, b in zip(self.camera_position, self.target_position)]
                cross = [direction[1] * self.up_vector[2] - direction[2] * self.up_vector[1],
                         direction[2] * self.up_vector[0] - direction[0] * self.up_vector[2],
                         direction[0] * self.up_vector[1] - direction[1] * self.up_vector[0]]
                import math
                if not all(math.isfinite(v) for v in direction + cross) or not any(cross):
                    raise ValueError("Camera direction/up must be finite, nonzero and nonparallel")
            elif any(v is not None for v in frame):
                raise ValueError("Frame vectors belong only to set_frame")
        return self


class LoadInput(CommandInput):
    artifact: str = Field(min_length=1, max_length=240, description="Project-relative ASCII .str or a .dtm with paired .str and triangles.csv in runs/deliverables; source bytes preserved")


class InspectMeshInput(CommandInput):
    artifact: str = Field(min_length=1, max_length=240, description="Project-relative DTM under runs/deliverables with its actual paired STR")
    expected_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class SourceInput(StrictInput):
    source_run: Literal["chat-native-update-01"] = "chat-native-update-01"


class SectionPrepareInput(SourceInput):
    delivery_id: Id
    section_id: Literal["H-H", "A-A"] = "H-H"


class SectionInput(StrictInput):
    delivery_id: Id


class SectionPlotInput(StrictInput):
    command_id: Id
    delivery_id: Id


class TaskInput(StrictInput):
    task_id: Id


class Step(StrictInput):
    id: Id
    action: Literal["create_drawing", "build_surface", "read_object", "preview", "apply", "save", "restore", "view", "load_artifact", "reuse_update", "prepare_section", "plot_section", "finalize_section"]
    arguments: dict
    depends_on: list[Id] = Field(default_factory=list, max_length=30)


class PlanInput(TaskInput):
    steps: list[Step] = Field(min_length=1, max_length=30)


class RecipeInput(StrictInput):
    recipe_id: Id
    version: Id = "v1"


class SaveRecipeInput(RecipeInput):
    task_id: Id


class ReuseRecipeInput(RecipeInput):
    task_id: Id
    step_arguments: dict = Field(default_factory=dict, max_length=30)


class RecordInput(StrictInput):
    kind: Literal["fact", "rule"]
    key: Id


class StoreRecordInput(RecordInput):
    version: Id
    value: dict = Field(max_length=50)
    evidence_artifact: str = Field(min_length=1, max_length=240)
    user_instruction: str | None = Field(default=None, min_length=1, max_length=2000)


class SessionService(NativeSessionCore):
    def __init__(self, project=ROOT):
        super().__init__(project)
        self.tasks = ProjectTaskStore(self.project, {name: self._action(name) for name in
            ("create_drawing", "build_surface", "read_object", "preview", "apply", "save", "restore", "view", "load_artifact",
             "reuse_update", "prepare_section", "plot_section", "finalize_section")})

    def _action(self, name):
        def execute(arguments):
            result = self.perform(name, arguments)
            status = result.get("state", "SUCCEEDED")
            artifacts = []
            for key in ("loaded", "saved", "candidate", "applied", "restored"):
                if result.get(key, {}).get("exported"):
                    artifacts.append(result[key]["exported"])
            artifacts.extend(result.get("surface", {}).get("artifacts", {}).values())
            return {"status": status, "output": result,
                    "evidence": {"session_id": arguments.get("session_id"), "artifacts": artifacts,
                                 "native_readback": name not in {"reuse_update", "prepare_section", "finalize_section"}}}
        return execute

    def inspect_mesh(self, params: InspectMeshInput):
        relative = Path(params.artifact)
        if relative.is_absolute() or ".." in relative.parts or not relative.parts or relative.parts[0] not in {"runs", "deliverables"} or relative.suffix.lower() != ".dtm":
            raise ValueError("Inspect one selected DTM copy under project runs/deliverables")
        return self.get(params.session_id).inspect_mesh_copy(params.command_id, self.project / relative, params.expected_sha256)

    def create_drawing(self, params: CreateDrawingInput | dict) -> dict:
        if isinstance(params, dict):
            params = CreateDrawingInput.model_validate(params)
        from start_companion_session import start

        polylines_data = [p.model_dump() for p in params.polylines] if params.polylines else None
        points_data = [p.model_dump(exclude_none=True) for p in params.points] if params.points else None
        rows = build_drawing_rows(
            polylines=polylines_data,
            points=points_data,
            geometry_label=params.geometry_label,
        )

        drawings_dir = (self.project / "runs" / "drawings").resolve()
        if not drawings_dir.is_relative_to(self.project / "runs"):
            raise ValueError("Drawing directory escapes project runs/")
        directory = drawings_dir / params.run_id
        if not directory.resolve().is_relative_to(drawings_dir):
            raise ValueError("Drawing run directory escapes project")
        drawings_dir.mkdir(parents=True, exist_ok=True)
        artifact_rel = f"runs/drawings/{params.run_id}/drawing.str"
        artifact_path = self.project / artifact_rel
        request_path = directory / "request.json"
        if any(not path.resolve().is_relative_to(directory.resolve()) for path in (artifact_path, request_path)):
            raise ValueError("Drawing file path escapes its reserved directory")
        intent = dict(schema="surpac-drawing/v1", geometry_label=params.geometry_label,
            coordinate_convention=params.coordinate_convention, geometry_sha256=geometry_digest(rows))
        try:
            directory.mkdir()
        except FileExistsError:
            if not request_path.is_file() or not artifact_path.is_file():
                raise ValueError("Incomplete drawing reservation; preserve it and reconcile before a new launch")
            prior = json.loads(request_path.read_text(encoding="utf8"))
            expected = {key: prior.get(key) for key in intent}
            if expected != intent:
                raise ValueError("Drawing identity/label changed; overwrite forbidden")
            if hashlib.sha256(artifact_path.read_bytes()).hexdigest() != prior.get("source_sha256"):
                raise ValueError("Drawing source changed; overwrite forbidden")
        else:
            # Exclusive directory reservation prevents concurrent callers from replacing the source.
            write_native_string(artifact_path, rows, description=params.geometry_label)
            write_json(request_path, dict(intent,
                source_sha256=hashlib.sha256(artifact_path.read_bytes()).hexdigest()))

        binding = start(params.run_id, artifact_rel)
        connected = self.connect(binding["identity"]["pid"])
        state = self.get(connected["session_id"]).object_state("sp_companion_base")
        original = self.project / artifact_rel
        if hashlib.sha256(original.read_bytes()).hexdigest() != binding["source_sha256"]:
            raise ValueError("Source changed after native launch; preserve this owned session and reconcile it")
        initial_checks = verify_geometry(read_native_string(original), state["geometry"])
        return dict(
            connected,
            loaded=state,
            source_artifact=binding["source_artifact"],
            source_sha256=binding["source_sha256"],
            source_point_count=binding["source_point_count"],
            source_preserved=binding["source_preserved"],
            initial_native_copy_checks=initial_checks,
            reused_live_session=binding.get("reused_live_session", False),
            geometry_label=params.geometry_label,
        )

    def perform(self, action, data):
        if action == "create_drawing":
            return self.create_drawing(data)
        if action == "build_surface":
            params = SurfaceInput.model_validate(data)
            return self.get(params.session_id).build_surface(params.command_id,
                params.target.model_dump(), coordinate_convention=params.coordinate_convention,
                breaklines=params.breaklines, check_distance_m=params.check_distance_m,
                contours=params.contours.model_dump() if params.contours else None)
        if action == "plot_section":
            from section_native import run_plot
            params = SectionPlotInput.model_validate(data)
            return run_plot(self.project, params.delivery_id, params.command_id)
        if action in {"reuse_update", "prepare_section", "finalize_section"}:
            from section_delivery import prepare_delivery, finalize_delivery, scoped_path, compute_sha256
            models = {"reuse_update": SourceInput, "prepare_section": SectionPrepareInput, "finalize_section": SectionInput}
            params = models[action].model_validate(data)
            if action == "finalize_section":
                delivery = finalize_delivery(scoped_path(self.project, f"runs/section-delivery/{params.delivery_id}"), self.project)
                return {"state": "SUCCEEDED" if delivery["status"] == "VERIFIED_PACKAGE_FILES" else "FAILED", "delivery": delivery}
            source = scoped_path(self.project, f"runs/{params.source_run}")
            job = json.loads((source / "job.json").read_text(encoding="utf8"))
            evidence = json.loads((source / "independent_verification.json").read_text(encoding="utf8"))
            if job["state"] != "SUCCEEDED" or job["plan_sha256"] != compute_sha256(source / "plan.json") or evidence["status"] != "PASS_NATIVE_INCREMENTAL_UPDATE_AND_REBUILD":
                raise ValueError("A verified registered source update is required")
            if not evidence.get("evidence_hashes"):
                raise ValueError("Source update has no artifact fingerprints")
            for name, sha in evidence["evidence_hashes"].items():
                file = scoped_path(source, name)
                if not file.is_file() or compute_sha256(file) != sha:
                    raise ValueError(f"Accepted update artifact changed: {name}")
            if action == "reuse_update":
                return {"state": "SUCCEEDED", "source_run": params.source_run, "evidence_reused": True,
                        "new_model_calculation": False, "verification_sha256": compute_sha256(source / "independent_verification.json"),
                        "database_counts": evidence["database_counts"], "comparisons": evidence["comparisons"],
                        "limits": evidence.get("limits", [])}
            prepared = prepare_delivery(self.project, params.delivery_id, params.source_run, params.section_id)
            return {"state": "SUCCEEDED", "delivery_id": params.delivery_id, "prepared": prepared}
        models = {"read_object": ObjectInput, "preview": PreviewInput, "apply": ApplyInput,
                  "restore": RestoreInput, "save": SaveInput, "view": ViewInput, "load_artifact": LoadInput,
                  "pick": CommandInput, "get_command": CommandInput, "state": SessionInput}
        params = models[action].model_validate(data)
        return self.perform_core(action, params.model_dump(exclude_none=True))

    def save_recipe(self, params):
        record = self.tasks.get(params.task_id)
        if record["status"] != "SUCCEEDED":
            raise ValueError("Only a completed task can become a verified project recipe")
        return self.tasks.save_recipe(params.recipe_id, record["plan"]["steps"],
            version=params.version, provenance={"task_id": params.task_id,
                "plan_sha256": record["plan_sha256"], "scope": "verified project-local finite workflow"})

    def store_record(self, params):
        relative = Path(params.evidence_artifact)
        if relative.is_absolute() or ".." in relative.parts or relative.parts[0] not in {"runs", "docs", "deliverables", "templates"}:
            raise ValueError("Evidence must be a project run, document, template or deliverable")
        evidence = (self.project / relative).resolve()
        if not evidence.is_relative_to(self.project) or not evidence.is_file():
            raise ValueError("Evidence file is missing or outside this project")
        if params.kind == "rule" and not params.user_instruction:
            raise ValueError("A project rule needs the actual user instruction; model suggestions are not confirmed rules")
        if len(json.dumps(params.value, ensure_ascii=False, allow_nan=False)) > 10000:
            raise ValueError("Store a compact fact/rule, not a raw table or log")
        return self.tasks.save_knowledge(params.kind, params.key, params.value, version=params.version,
            provenance={"evidence_artifact": relative.as_posix(),
                "sha256": hashlib.sha256(evidence.read_bytes()).hexdigest(),
                "user_instruction": params.user_instruction,
                "claim": "Recorded with source hash; file integrity does not establish geological truth"})


def mutation_reply(value):
    """Do not serialize a failed/unknown write as a successful MCP tool call.

    State queries still return the record normally so Agents can reconcile it.
    The original command/task ID and persisted evidence remain available.
    """
    result = _public(value)
    if result.get("state") in {"FAILED", "CANCELLED", "UNKNOWN_REQUIRES_RECONCILIATION"}:
        raise ToolError(json.dumps(dict(result, next=(
            "Reconcile the same command_id with surpac_get_command or the same task_id with surpac_get_task. "
            "Inspect its recorded error before retrying; a new ID is a new write, not a retry.")), ensure_ascii=False))
    return result


def register(mcp):
    service = SessionService()
    hint = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
    replay_hint = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)
    destructive_hint = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False)
    task_execution_hint = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False)
    read_hint = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)

    @mcp.tool(name="surpac_list_sessions", annotations=read_hint)
    async def list_sessions() -> dict:
        """List verified local Surpac identities. Does not open a window or implicitly choose a writer."""
        return await asyncio.to_thread(service.list_sessions)

    @mcp.tool(name="surpac_connect_session", annotations=destructive_hint)
    async def connect(params: ConnectInput) -> dict:
        """Bind an explicit existing PID to this project after native cwd readback. Never changes global settings."""
        return _public(await asyncio.to_thread(service.connect, params.pid))

    @mcp.tool(name="surpac_open_work_copy", annotations=hint)
    async def open_copy(params: OpenCopyInput) -> dict:
        """Open a real project ASCII STR in an owned Surpac 2020 work copy. No synthetic geometry or global settings. A repeated run_id reuses only the same verified live identity and unchanged input; an uncertain/ended launch must be reconciled, never silently relaunched. Returns the bound session and fresh native object digest."""
        return _public(await asyncio.to_thread(service.open_work_copy, params.run_id, params.artifact))

    @mcp.tool(name="surpac_create_drawing", annotations=hint)
    async def create_drawing(params: CreateDrawingInput) -> dict:
        """Create a new source-bound drawing STR from explicitly supplied local metre XYZ coordinates and open it in an owned Surpac 2020 session. Labelled USER_SUPPLIED_GEOMETRY or SYNTHETIC engineering fixture, never measured geological samples."""
        return _public(await asyncio.to_thread(service.create_drawing, params))

    @mcp.tool(name="surpac_inspect_mesh_artifact", annotations=hint)
    async def inspect_mesh(params: InspectMeshInput) -> dict:
        """Copy and natively reopen a selected SHA-bound DTM/STR pair into a new layer, export its actual triangles and compute finite-coordinate bounds/areas/degeneracy. Use for a newly generated native DTM that has no reference triangles.csv yet. This first inspection does NOT verify a reference-triangle match, geological validity or units; strict reference-verified imports still use surpac_load_artifact. Original files are preserved."""
        return mutation_reply(await asyncio.to_thread(service.inspect_mesh, params))

    def add(name, model, action, doc):
        async def call(params):
            result = await asyncio.to_thread(service.perform, action, params.model_dump())
            return _public(result) if action in {"state", "read_object", "get_command", "reuse_update"} else mutation_reply(result)
        call.__annotations__ = {"params": model, "return": dict}
        call.__doc__ = doc
        if action in {"state", "read_object", "reuse_update"}:
            annotations = read_hint
        elif action in {"apply", "restore", "view"}:
            annotations = destructive_hint
        else:
            annotations = hint
        mcp.tool(name=name, annotations=annotations)(call)

    add("surpac_get_session_state", SessionInput, "state", "Read native layers, PID and camera in the bound session. Refuse while a native selection/update owns the writer lock.")
    add("surpac_get_object_state", ObjectInput, "read_object", "Read the actual native String geometry and attributes to obtain a fresh target digest. A digest records state, not geological correctness or permanent identity.")
    add("surpac_pick_object", CommandInput, "pick", "Start one native SclSelectPoint interaction and return a traceable command. In Surpac function-centric/Orbit mode choose a point or press Esc; poll surpac_get_command without sending other native RPCs. Cancelling chat wait is not native cancellation.")
    add("surpac_get_command", CommandInput, "get_command", "Read typed edit/save/selection command evidence; reconcile the same ID without replay. Native function IDs instead use surpac_function_get. Querying a pending selection does not send a second RPC.")
    add("surpac_preview_change", PreviewInput, "preview", "Create and independently verify an editable candidate in a new native layer; retain the original. For drag_point_in_view first capture with layer/expected_digest, resolve the vertex with query_view_vertices, then pass its segment-local identity, capture ID/image SHA, end_pixel and explicit constraint. This converts a view movement to native coordinates without host input; locked axes and closed endpoints are retained. restore_descriptions copies D1-D100 from a fresh source ObjectRef only when all ordered IDs and XYZ match; preserves target coordinates, refuses changed topology and creates a new branch. Apply rechecks source/base/candidate digests; then save/reopen. Explicit end/east/metre/Z convention is required for extension. New points have no invented assay/depth attributes.")
    add("surpac_apply_change", ApplyInput, "apply", "Recheck original and exact candidate digests; apply only the verified preview into a new working-copy layer. Manual changes invalidate the preview. Same command ID never replays.")
    add("surpac_restore_checkpoint", RestoreInput, "restore", "Restore the checkpoint into a new native branch while retaining later manual work. This is object recovery, not universal Undo or deletion.")
    add("surpac_save_copy", SaveInput, "save", "Save a fresh native String copy, reopen it in a separate editable layer, then independently verify coordinates, order and supported D1-D100 description fields within the documented length limit.")
    add("surpac_set_view", ViewInput, "view", "Use only documented native display visibility and camera actions on a project-bound session; no arbitrary SCL/Tcl.")
    add("surpac_load_artifact", LoadInput, "load_artifact", "Load a project ASCII STR or a DTM with paired STR and triangles.csv into a new layer. Preserve source bytes and verify native coordinates/identities by independent export. Binary standalone STR is not supported.")
    add("surpac_build_surface", SurfaceInput, "build_surface", "Create a native Surpac2020 XY terrain DTM from a fresh source-layer digest, with explicit breaklines and optional metre-Z contours. Preserve the source, reopen the native STR/DTM pair and independently verify triangles, source vertices, breakline edges, coverage and contour coordinates. Convex-hull terrain only; no clipping, implicit fault interpretation or arbitrary Tcl.")
    add("surpac_reuse_verified_update", SourceInput, "reuse_update", "Read and verify fingerprints of the accepted historical Macpass update. Reuses existing results without recomputation; does not treat historical replay as new field data.")
    add("surpac_prepare_section", SectionPrepareInput, "prepare_section", "Prepare one source-bound H-H or A-A delivery from the accepted update: editable STR copies, change table, diagnostic figure, report and scoped native plot template. Does not yet execute Surpac.")
    add("surpac_plot_section", SectionPlotInput, "plot_section", "Execute a prepared fixed native plot in one dedicated owned Surpac process with the shared writer lock. The process exits after its receipt; existing interactive sessions are untouched. Same command never launches twice. Does not reopen or approve the DWF.")
    add("surpac_finalize_section", SectionInput, "finalize_section", "Verify source and output fingerprints, native receipt identity and restoration, DWF ZIP CRC, XML, vectors, metre units and actual fit scale. Container validation is separate from fresh native reopening and geological review.")

    @mcp.tool(name="surpac_plan_task", annotations=replay_hint)
    async def plan_task(params: PlanInput) -> dict:
        """Plan a new finite composition of current typed actions. References start at the prior action receipt: e.g. {\"$step\":\"load\",\"path\":[\"output\",\"loaded\",\"layer\"]}. Every referenced step must also appear explicitly in depends_on. No scripts, shell or global recipe required."""
        return _public(await asyncio.to_thread(service.tasks.plan, params.task_id, [v.model_dump() for v in params.steps]))

    @mcp.tool(name="surpac_submit_task", annotations=task_execution_hint)
    async def submit_task(params: TaskInput) -> dict:
        """Execute a project plan once. Reuse completed receipts; unknown actions stop the chain and are never blindly replayed."""
        return mutation_reply(await asyncio.to_thread(service.tasks.submit, params.task_id))

    @mcp.tool(name="surpac_get_task", annotations=read_hint)
    async def get_task(params: TaskInput) -> dict:
        """Read persisted task state without executing any action."""
        return _public(await asyncio.to_thread(service.tasks.get, params.task_id))

    @mcp.tool(name="surpac_save_project_recipe", annotations=replay_hint)
    async def save_recipe(params: SaveRecipeInput) -> dict:
        """Save an immutable version of a completed finite task for reuse in this project. Does not publish a global capability."""
        return _public(await asyncio.to_thread(service.save_recipe, params))

    @mcp.tool(name="surpac_get_project_recipe", annotations=read_hint)
    async def get_recipe(params: RecipeInput) -> dict:
        """Read one exact project recipe version and provenance; no execution."""
        return _public(await asyncio.to_thread(service.tasks.get_recipe, params.recipe_id, params.version))

    @mcp.tool(name="surpac_plan_from_recipe", annotations=replay_hint)
    async def plan_recipe(params: ReuseRecipeInput) -> dict:
        """Create a new plan from a saved version, replacing complete step argument maps for new input. New command IDs are required for new writes; submit separately."""
        return _public(await asyncio.to_thread(service.tasks.plan_recipe, params.task_id, params.recipe_id,
            version=params.version, step_arguments=params.step_arguments))

    @mcp.tool(name="surpac_store_project_record", annotations=replay_hint)
    async def store_record(params: StoreRecordInput) -> dict:
        """Store a compact project fact or explicitly user-confirmed rule with an existing evidence file hash. Quote only a real user instruction for rules. This records provenance, not scientific approval. Corrections use a new immutable version."""
        return _public(await asyncio.to_thread(service.store_record, params))

    @mcp.tool(name="surpac_get_project_record", annotations=read_hint)
    async def get_record(params: RecordInput) -> dict:
        """Read/export all versions of one project fact/rule, including evidence and corrections; no native call."""
        return _public(await asyncio.to_thread(service.tasks.get_knowledge, params.kind, params.key))

    return service
