"""Prepare exact envelopes from already reopened native mesh snapshots.

The Agent composes this data operation with the existing OBJ TO DTM function and
a new native mesh inspection. This module never claims that an OBJ is a DTM.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Literal

from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field

from mesh_query_mcp import Coordinate, Identifier, Sha256, _load_mesh, _owned_path, _receipt
from session_mcp_tools import mutation_reply


class MeshSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    inspection_command_id: Identifier
    expected_triangles_sha256: Sha256


class EnvelopeInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    session_id: Identifier
    command_id: Identifier
    surface_a: MeshSnapshot
    surface_b: MeshSnapshot
    operation: Literal["lower", "upper"]
    coordinate_convention: Literal["LOCAL_METRE_XYZ"]
    coverage: Literal["intersection"]
    tolerance_m: Coordinate = Field(default=1e-8, ge=1e-10, le=0.001)
    max_output_triangles: int = Field(default=20000, ge=1, le=100000)


class VerifyEnvelopeInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    session_id: Identifier
    preparation_command_id: Identifier
    expected_envelope_sha256: Sha256
    native_mesh: MeshSnapshot
    tolerance_m: Coordinate = Field(default=1e-8, ge=1e-10, le=0.001)


def _mesh(params: EnvelopeInput, ref: MeshSnapshot, root, sessions):
    bound = SimpleNamespace(session_id=params.session_id, **ref.model_dump())
    rows, artifact = _load_mesh(bound, root, sessions)
    return [[list(row[i:i + 3]) for i in (3, 6, 9)] for row in rows], artifact


def prepare_envelope(params: EnvelopeInput, root: Path, sessions) -> dict:
    from surpac_bridge.surface_envelope import compute_envelope

    root = Path(root).resolve()
    a, artifact_a = _mesh(params, params.surface_a, root, sessions)
    b, artifact_b = _mesh(params, params.surface_b, root, sessions)
    intent = dict(action="prepare_surface_envelope", **params.model_dump(exclude={"command_id", "session_id"}))

    def work(directory):
        computed = compute_envelope(a, b, operation=params.operation,
            tolerance_m=params.tolerance_m, max_output_triangles=params.max_output_triangles)
        if not computed["triangles"]:
            raise ValueError("The surfaces have no common positive-area footprint")
        # Keep duplicate per-face vertices deliberately. The native converter
        # accepts them; sharing/merging is verified on the reopened DTM.
        obj_lines = []
        for triangle in computed["triangles"]:
            obj_lines.extend("v " + " ".join(format(v, ".17g") for v in point) for point in triangle)
        for i in range(len(computed["triangles"])):
            obj_lines.append(f"f {3*i+1} {3*i+2} {3*i+3}")
        data = {
            "envelope.obj": ("\n".join(obj_lines) + "\n").encode("ascii"),
            "envelope.json": (json.dumps(computed, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf8"),
        }
        artifacts, hashes = {}, {}
        for name, content in data.items():
            destination = directory / name
            with destination.open("xb") as stream:
                stream.write(content)
            if destination.read_bytes() != content:
                raise ValueError("Envelope artifact readback failed")
            artifacts[name] = destination.relative_to(root).as_posix()
            hashes[name] = hashlib.sha256(content).hexdigest()
        # Recheck pinned snapshots after the calculation, before recording success.
        _mesh(params, params.surface_a, root, sessions)
        _mesh(params, params.surface_b, root, sessions)
        stage_id = "env_" + hashlib.sha256((params.session_id + "/" + params.command_id).encode()).hexdigest()[:16]
        return dict(envelope=dict(operation=params.operation, coverage="intersection",
            coordinate_convention=params.coordinate_convention,
            triangle_count=len(computed["triangles"]), checks=computed["checks"],
            source_snapshots=[artifact_a, artifact_b], artifacts=artifacts, sha256=hashes,
            native_output_verified=False,
            next_stage_tool="surpac_session_stage_inputs",
            next_stage_parameters=dict(session_id=params.session_id, command_id=stage_id,
                files=[dict(source=(directory / "envelope.obj").as_posix(),
                    source_sha256=hashes["envelope.obj"], name="envelope.obj")]),
            next_native_function="OBJ TO DTM",
            next_native_parameters=dict(forms=dict(importWavefrontObj=dict(
                filename=f"inputs-{stage_id}/envelope.obj",
                outputfile=f"{stage_id}1.dtm"))),
            next_verification="Inspect the generated DTM/STR pair, compare its triangles against envelope.json, then retain the native files."),
            source_snapshots_preserved=True)

    result = sessions.get(params.session_id)._command(params.command_id, intent, work)
    # A repeated ID may reuse a result only while its actual output bytes match.
    if result.get("state") == "SUCCEEDED":
        envelope = result["envelope"]
        for name, artifact in envelope["artifacts"].items():
            expected = root / "runs" / "surpac-session" / params.session_id / params.command_id / name
            actual = (root / artifact).resolve()
            if actual != expected or not actual.is_relative_to(root) \
                    or hashlib.sha256(actual.read_bytes()).hexdigest() != envelope["sha256"][name]:
                raise ValueError("Prepared envelope artifact changed; reconcile the original command")
    return result


def verify_envelope(params: VerifyEnvelopeInput, root: Path, sessions) -> dict:
    from surpac_bridge.mesh_comparison import compare_triangles

    root = Path(root).resolve()
    prepared = _receipt(sessions, params.session_id, params.preparation_command_id, "prepare_surface_envelope")
    saved = prepared["envelope"]
    if saved["sha256"]["envelope.json"] != params.expected_envelope_sha256:
        raise ValueError("Prepared envelope receipt digest differs")
    path = _owned_path(root, params.session_id, params.preparation_command_id, "envelope.json",
        saved["artifacts"]["envelope.json"])
    if path.stat().st_size > 64 * 1024 * 1024:
        raise ValueError("Envelope JSON exceeds64MiB")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != params.expected_envelope_sha256:
        raise ValueError("Prepared envelope bytes changed")
    expected = json.loads(raw)["triangles"]
    bound = SimpleNamespace(session_id=params.session_id, **params.native_mesh.model_dump())
    rows, triangles_artifact = _load_mesh(bound, root, sessions)
    actual = [[list(row[i:i + 3]) for i in (3, 6, 9)] for row in rows]
    comparison = compare_triangles(expected, actual, params.tolerance_m)
    inspected = _receipt(sessions, params.session_id, params.native_mesh.inspection_command_id, "inspect_mesh_copy")
    source = Path(inspected["intent"]["source"]).resolve()
    if source.suffix.lower() != ".dtm" or not source.is_relative_to(root):
        raise ValueError("Native result must be a project-owned DTM/STR pair")
    files = {}
    for native in (source, source.with_suffix(".str")):
        sha = inspected["source_hashes"].get(native.name)
        if not sha or hashlib.sha256(native.read_bytes()).hexdigest() != sha:
            raise ValueError("Native DTM/STR changed since reopening; inspect it again")
        files[native.relative_to(root).as_posix()] = sha
    # Confirm the two original source snapshots remain exactly the selected inputs.
    original = prepared["intent"]
    for ref in (original["surface_a"], original["surface_b"]):
        _load_mesh(SimpleNamespace(session_id=params.session_id, **ref), root, sessions)
    return dict(state="VERIFIED_NATIVE_SURFACE_ENVELOPE", session_id=params.session_id,
        operation=saved["operation"], coverage=saved["coverage"],
        coordinate_convention=saved["coordinate_convention"],
        preparation_command_id=params.preparation_command_id,
        expected_envelope_sha256=params.expected_envelope_sha256,
        native_mesh=params.native_mesh.model_dump(), triangles_artifact=triangles_artifact,
        comparison=comparison, computed_footprint_checks=saved["checks"], native_files=files,
        native_save_and_reopen_verified=True, source_snapshots_preserved=True)


def register(mcp, root, sessions):
    @mcp.tool(name="surpac_prepare_surface_envelope", annotations=ToolAnnotations(
        readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
    async def prepare(params: EnvelopeInput) -> dict:
        """Calculate the exact piecewise-planar lower/upper envelope of two hash-bound native mesh inspections from the same session. Declare local metre XYZ and intersection footprint explicitly. Retains source snapshots and creates an OBJ plus triangle/provenance/check JSON. First call the returned next_stage_tool/parameters to copy that exact OBJ into the native work directory; then use next_native_function/parameters, inspect the saved DTM/STR pair and compare triangles. This preparation does not yet create or verify a native DTM. Refuses vertical/overlapping TINs, inconsistent shared heights, changed snapshots, empty footprint or the declared triangle budget; no rasterization, extrapolation or implicit geological interpretation."""
        return mutation_reply(await asyncio.to_thread(prepare_envelope, params, root, sessions))

    @mcp.tool(name="surpac_verify_surface_envelope", annotations=ToolAnnotations(
        readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
    async def verify(params: VerifyEnvelopeInput) -> dict:
        """Verify the actual saved/reopened native DTM against a prepared lower/upper envelope. Binds the preparation JSON and native inspection by SHA256, compares every triangle independent of face/vertex order, checks current DTM/STR bytes and original snapshots, and returns exact native files. Does not run Surpac, change files or infer geological validity. If a mesh/file changed, obtain a fresh native inspection before continuing."""
        return await asyncio.to_thread(verify_envelope, params, root, sessions)
