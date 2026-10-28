"""Native-mesh geometry queries for an already inspected work-copy session."""
from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from typing import Annotated

from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field

from surpac_bridge.image_artifacts import read_png
from surpac_bridge.session_commands import mesh_rows_bytes, mesh_snapshot_bytes
from surpac_bridge.view_ray import make_view_ray
from surpac_bridge.measurement_reporting import (
    calculate_xyz, format_measurement, persist_measurement_report, verify_measurement_report,
)

Coordinate = Annotated[float, Field(allow_inf_nan=False)]
Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")]
Sha256 = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class RayInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    session_id: Identifier
    inspection_command_id: Identifier
    expected_triangles_sha256: Sha256
    origin: list[Coordinate] = Field(min_length=3, max_length=3)
    direction: list[Coordinate] = Field(min_length=3, max_length=3)
    max_distance: Coordinate | None = Field(default=None, ge=0)
    max_hits: int = Field(default=20, ge=1, le=200)


class PixelInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    session_id: Identifier
    inspection_command_id: Identifier
    expected_triangles_sha256: Sha256
    capture_command_id: Identifier
    expected_image_sha256: Sha256
    pixel: list[Coordinate] = Field(min_length=2, max_length=2)
    max_hits: int = Field(default=20, ge=1, le=200)


class MeasureInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    point_a: list[Coordinate] = Field(min_length=3, max_length=3)
    point_b: list[Coordinate] = Field(min_length=3, max_length=3)


class MeasurementReportInput(MeasureInput):
    report_id: Identifier


class VerifyMeasurementReportInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    report_id: Identifier
    expected_input_sha256: Sha256


def measure_xyz(params: MeasureInput) -> dict:
    """Calculate Cartesian separation without assuming a coordinate unit."""
    facts = calculate_xyz(params.point_a, params.point_b)
    return dict(facts, report_text=format_measurement(facts))


def _receipt(sessions, session_id: str, command_id: str, action: str) -> dict:
    record = sessions.get(session_id).get_command(command_id)
    if record.get("state") != "SUCCEEDED" or record.get("session_id") != session_id \
            or record.get("command_id") != command_id or record.get("intent", {}).get("action") != action:
        raise ValueError("A completed matching session receipt is required")
    return record


def _owned_path(root: Path, session_id: str, command_id: str, filename: str, artifact: str) -> Path:
    root = Path(root).resolve()
    session_base = (root / "runs" / "surpac-session").resolve()
    expected = session_base / session_id / command_id / filename
    actual = (root / artifact).resolve()
    if not session_base.is_relative_to(root) or not actual.is_relative_to(session_base) \
            or actual != expected:
        raise ValueError("Artifact path does not match the owning session and command")
    return actual


def _load_mesh(params, root: Path, sessions):
    record = _receipt(sessions, params.session_id, params.inspection_command_id, "inspect_mesh_copy")
    inspection = record.get("inspection", {})
    if inspection.get("session_id") != params.session_id or inspection.get("native_reopen_verified") is not True:
        raise ValueError("A native mesh inspection for this session is required")
    expected = params.expected_triangles_sha256
    if inspection.get("triangles_sha256") != expected:
        raise ValueError("Mesh receipt digest is missing or differs; perform a fresh native inspection")
    artifact = inspection.get("triangles_artifact")
    if not isinstance(artifact, str):
        raise ValueError("Mesh artifact path is missing")
    path = _owned_path(root, params.session_id, params.inspection_command_id, "native-triangles.csv", artifact)
    data = mesh_snapshot_bytes(path)
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError("Mesh artifact SHA256 changed after inspection")
    return mesh_rows_bytes(data), artifact


def _trace(params, rows, artifact, origin, direction, max_distance=None):
    from surpac_bridge.mesh_ray_query import trace_ray_triangles
    result = trace_ray_triangles(rows, origin, direction, max_distance=max_distance, max_hits=params.max_hits)
    return dict(result, session_id=params.session_id, inspection_command_id=params.inspection_command_id,
                triangles_artifact=artifact, triangles_sha256=params.expected_triangles_sha256,
                identity_semantics="SCL_GET_ID_NOT_GRAPHICAL_SELECTION_INDEX",
                distance_reference="RAY_ORIGIN_IN_PROJECT_UNITS",
                native_gui_selection_changed=False,
                scope="Geometry intersection against the saved native triangle snapshot, in project coordinate units",
                limitations=["Not a native graphics selection; other layers, visibility, clipping and later edits are not checked",
                             "Native mesh inspection does not establish geological correctness"])


def perform_ray(params: RayInput, root, sessions) -> dict:
    rows, artifact = _load_mesh(params, root, sessions)
    return _trace(params, rows, artifact, params.origin, params.direction, params.max_distance)


def perform_pixel(params: PixelInput, root, sessions) -> dict:
    rows, artifact = _load_mesh(params, root, sessions)
    capture = _receipt(sessions, params.session_id, params.capture_command_id, "capture_view")
    image = capture.get("image", {})
    if image.get("sha256") != params.expected_image_sha256 or not isinstance(image.get("artifact"), str):
        raise ValueError("Captured image digest or artifact is missing or differs")
    _owned_path(root, params.session_id, params.capture_command_id, "viewport.png", image["artifact"])
    metadata, _ = read_png(Path(root).resolve(), image["artifact"], params.expected_image_sha256)
    bounds = {axis: [min(row[3 + vertex * 3 + i] for row in rows for vertex in range(3)),
                     max(row[3 + vertex * 3 + i] for row in rows for vertex in range(3))]
              for i, axis in enumerate("xyz")}
    ray = make_view_ray(capture.get("viewport"), params.pixel, bounds, [metadata["width"], metadata["height"]])
    result = _trace(params, rows, artifact, ray["origin"], ray["direction"])
    result.update(capture_command_id=params.capture_command_id, image_artifact=image["artifact"],
                  image_sha256=params.expected_image_sha256, pixel=list(params.pixel), ray=ray)
    result["limitations"].append("The image and mesh are separate snapshots; visual hit equivalence is not verified")
    result["limitations"].append("Pixel-ray hit distances start at the computed ray origin before the mesh bounds, not at the camera")
    return result


def register(mcp, root: Path, sessions):
    hints = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)

    @mcp.tool(name="surpac_measure_xyz", annotations=hints)
    async def measure(params: MeasureInput) -> dict:
        """Calculate the 3D Euclidean separation and XYZ difference between two points. Inputs must already share the same Cartesian project coordinate basis. Distance is in project units; no CRS, datum, metre unit, axis direction or geographic distance is inferred. Do not call negative X west or positive Z up unless a source establishes the directions. Read-only and does not run Surpac."""
        return measure_xyz(params)

    @mcp.tool(name="surpac_report_measurement", annotations=ToolAnnotations(
        readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False))
    async def report_measurement(params: MeasurementReportInput) -> dict:
        """Create a deterministic three-dimensional measurement report from two supplied points in the same Cartesian basis. Writes new report.md, measurement.json and receipt.json under runs/measurement-reports/report_id, then reads back and verifies the exact bytes. Units and geographical axis directions remain NOT_PROVIDED; no conversion is accepted or invented. Returns authoritative report_text, artifact paths and input SHA256. Deliver this file/text rather than rewriting its quantities. Existing IDs are reused only for identical inputs and unmodified files. This does not verify the coordinate provenance or launch Surpac."""
        return await asyncio.to_thread(persist_measurement_report, root, params.report_id,
                                       params.point_a, params.point_b)

    @mcp.tool(name="surpac_verify_measurement_report", annotations=hints)
    async def verify_report(params: VerifyMeasurementReportInput) -> dict:
        """Verify a saved measurement report using its original input SHA256. Recalculates all values and compares exact report, data and receipt bytes, rejecting altered units, invented directions, changed distances or changed inputs even if adjacent hashes were rewritten. Read-only; return the verified report artifact and report_text without changing quantities. Verification applies to these artifacts, not to arbitrary surrounding chat prose."""
        return await asyncio.to_thread(verify_measurement_report, root, params.report_id,
                                       params.expected_input_sha256)

    @mcp.tool(name="surpac_trace_mesh_ray", annotations=hints)
    async def trace_ray(params: RayInput) -> dict:
        """Find two-sided intersections of a world-space ray with an inspected native DTM snapshot. Give the inspection receipt's SHA256; returns SclGetId object/trisolation/triangle IDs, XYZ, distance and shared-edge ties. The positive triangle ID is not the zero-based SclSelectTriangle index. Uses project units; read-only and does not select an object in the Surpac GUI. Snapshot geometry is not a geological interpretation."""
        return await asyncio.to_thread(perform_ray, params, root, sessions)

    @mcp.tool(name="surpac_trace_mesh_pixel", annotations=hints)
    async def trace_pixel(params: PixelInput) -> dict:
        """Trace a zero-based PNG pixel through an orthographic native viewport capture into one inspected DTM snapshot from the same session. Supply both exact SHA256 values. Hit distances start at the computed ray origin before the mesh, NOT at the camera. Returns candidate intersections, not a native pick: layer visibility, clipping, occlusion and later changes are not checked. Perspective views are not supported. This never moves the mouse or changes GUI selection."""
        return await asyncio.to_thread(perform_pixel, params, root, sessions)
