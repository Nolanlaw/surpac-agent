"""Build and verify the Surpac producer manifest and GIS import receipt."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from . import PRODUCT_VERSION
from .commit_boundary import atomic_write_json, interprocess_lock
from .diagnostics import OperationRejected
from .dxf_units import MAX_DXF_SIZE, inspect_dxf_units


RECEIPT_REQUIRED = (
    "status", "transform_applied", "imported_counts", "max_position_error_m",
    "dropped_or_renamed_fields", "reopened_sha256",
)
SHA_MISMATCH = "SURPAC_E412_ARTIFACT_SHA_MISMATCH"
SPATIAL_REFERENCE_REQUIRED = "SURPAC_E422_SPATIAL_REFERENCE_REQUIRED"
OFFLINE_SCOPE = "OFFLINE_PORTABLE_SLICE_NOT_NATIVE_MDL_REOPEN"
SHA256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Identifier = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,95}$")]
Nonempty = Annotated[str, Field(min_length=1)]
ExecutionMode = Literal["NATIVE_SURPAC", "OFFLINE_PORTABLE_SLICE", "OFFLINE_PORTABLE_SLICE_NOT_NATIVE_MDL_REOPEN"]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Producer(Contract):
    mcp: Literal["surpac"]
    version: Nonempty
    surpac_build: Literal["2020-v7.2.22022.0"] | None
    execution_mode: ExecutionMode

    @model_validator(mode="after")
    def execution_provenance(self):
        if (self.execution_mode == "NATIVE_SURPAC" and self.surpac_build is None
                or self.execution_mode == OFFLINE_SCOPE and self.surpac_build is not None):
            raise ValueError("Record the build for native execution and null for a portable slice.")
        return self


class LocalGridTransform(Contract):
    status: Literal["NONE", "APPLIED", "UNKNOWN"]
    parameters_ref: Nonempty | None
    evidence_sha256: SHA256 | None

    @model_validator(mode="after")
    def evidence(self):
        if self.status == "APPLIED" and not (self.parameters_ref and self.evidence_sha256):
            raise ValueError("An applied local-grid transform requires SHA-bound evidence.")
        if (self.parameters_ref is None) != (self.evidence_sha256 is None):
            raise ValueError("Supply both the transform path and SHA, or explicit nulls.")
        return self


class SpatialReference(Contract):
    horizontal_crs_wkt2: Nonempty | None
    horizontal_crs_epsg: Annotated[str, Field(pattern=r"^EPSG:[1-9][0-9]*$")] | None
    vertical_datum: Nonempty | None
    axis_order: Literal["E_N_Z_UP"]
    handedness: Literal["right_handed"]
    xy_unit: Literal["metre", "foot", "unknown"]
    z_unit: Literal["metre", "foot", "unknown"]
    coord_epoch: float | None
    local_grid_transform: LocalGridTransform
    dip_convention: Literal["negative_down", "positive_down", "unknown"]
    dxf_insunits: Annotated[int, Field(ge=0)] | None
    coordinates_scaled_on_export: Literal[False]

    @model_validator(mode="after")
    def wkt2(self):
        wkt = self.horizontal_crs_wkt2
        if wkt is not None and not re.match(
            r"^\s*(?:PROJCRS|GEOGCRS|GEODCRS|GEOGRAPHICCRS|GEODETICCRS|"
            r"ENGCRS|BOUNDCRS|COMPOUNDCRS|DERIVEDPROJCRS)\s*[\[(]", wkt, re.I
        ):
            raise ValueError("Use a WKT2 CRS declaration or explicit null.")
        return self


class Artifact(Contract):
    role: Identifier
    path: Nonempty
    sha256: SHA256
    bytes: int = Field(ge=0)
    encoding: Nonempty


class GeometryChecks(Contract):
    closed: bool | None
    self_intersections: Annotated[int, Field(ge=0)] | None
    non_manifold_vertices: Annotated[int, Field(ge=0)] | None
    signed_volume_m3: float | None


class AtomicUnit(Contract):
    unit_id: Identifier
    kind: Literal["dtm_str_pair", "block_model_table", "drillhole_package", "dxf_with_crosswalk", "section_atlas"]
    files: list[Artifact] = Field(min_length=1)
    identity_crosswalk_ref: Nonempty | None
    geometry_checks: GeometryChecks

    @model_validator(mode="after")
    def atomic_files(self):
        paths = {item.path for item in self.files}
        if len({file.role for file in self.files}) != len(self.files) or len(paths) != len(self.files):
            raise ValueError("File roles and paths must be unique inside an atomic unit.")
        if self.identity_crosswalk_ref is not None and self.identity_crosswalk_ref not in paths:
            raise ValueError("Bind the identity crosswalk as a hashed member of the unit.")
        if self.kind == "dtm_str_pair":
            stems = {(PurePosixPath(path).with_suffix(""), PurePosixPath(path).suffix.lower()) for path in paths}
            if not any(suffix == ".dtm" and (stem, ".str") in stems for stem, suffix in stems):
                raise ValueError("Keep a DTM with its same-directory, same-name STR in one unit.")
        if self.kind == "dxf_with_crosswalk" and (
            not any(path.lower().endswith(".dxf") for path in paths) or self.identity_crosswalk_ref is None
        ):
            raise ValueError("A DXF unit requires its hashed identity crosswalk.")
        if self.kind == "section_atlas":
            roles = {file.role: PurePosixPath(file.path).suffix.lower() for file in self.files}
            if (roles != {"autoplot_dwf": ".dwf", "review_pdf": ".pdf", "editable_cdr": ".cdr"}
                    or len({PurePosixPath(path).with_suffix("") for path in paths}) != 1
                    or any(file.bytes == 0 for file in self.files)):
                raise ValueError("A section atlas requires a same-sheet DWF, PDF and CDR with nonempty bytes.")
        return self


class Manifest(Contract):
    schema_version: Literal["geo-icd/v1"] = Field(alias="schema")
    producer: Producer
    spatial_reference: SpatialReference
    atomic_units: list[AtomicUnit] = Field(min_length=1)
    missing_evidence: list[Nonempty]
    consumer_receipt_required: list[str]

    @model_validator(mode="after")
    def unit_ids_and_receipt_fields(self):
        if len({unit.unit_id for unit in self.atomic_units}) != len(self.atomic_units):
            raise ValueError("Atomic unit IDs must be unique.")
        if (set(self.consumer_receipt_required) != set(RECEIPT_REQUIRED)
            or len(self.consumer_receipt_required) != len(RECEIPT_REQUIRED)):
            raise ValueError("The manifest must require the geo-icd/v1 receipt fields.")
        return self


class Consumer(Contract):
    name: Nonempty
    version: Nonempty


class TransformEvidence(Contract):
    path: Nonempty
    sha256: SHA256


class ImportReceipt(Contract):
    schema_version: Literal["geo-icd-receipt/v1"] = Field(alias="schema")
    manifest_sha256: SHA256
    consumer: Consumer
    status: Literal["accepted", "rejected"]
    transform_applied: Nonempty
    imported_counts: dict[str, Annotated[int, Field(ge=0)]]
    max_position_error_m: Annotated[float, Field(ge=0)] | None
    dropped_or_renamed_fields: list[str]
    reopened_sha256: dict[str, SHA256]
    rejection_reasons: list[str]
    transform_evidence: TransformEvidence | None = None

    @model_validator(mode="after")
    def accepted_import(self):
        if self.status == "accepted" and (self.rejection_reasons or self.max_position_error_m is None):
            raise ValueError("An accepted import requires measured position error and zero rejection reasons.")
        if self.status == "rejected" and not self.rejection_reasons:
            raise ValueError("Record the evidence for a rejected import.")
        return self


def project_file(root, relative):
    """Resolve the manifest's portable, project-relative path vocabulary."""
    if not isinstance(relative, str) or "\\" in relative or ":" in relative:
        raise OperationRejected("SURPAC_E422_ARTIFACT_PATH", "Use a project-relative POSIX artifact path.")
    path = PurePosixPath(relative)
    if (path.is_absolute() or not path.parts or ".." in path.parts or path.as_posix() != relative
            or any(PureWindowsPath(part).is_reserved() or part.endswith((".", " ")) for part in path.parts)):
        raise OperationRejected("SURPAC_E422_ARTIFACT_PATH", "Use a normalized project-relative artifact path.")
    base = Path(root).resolve()
    full = (base / relative).resolve()
    if not full.is_relative_to(base):
        raise OperationRejected("SURPAC_E422_ARTIFACT_PATH", "Artifact resolves outside this project.")
    return full


def artifact_fingerprint(root, relative):
    path = project_file(root, relative)
    try:
        with path.open("rb") as stream:
            before = os.fstat(stream.fileno())
            sha = hashlib.file_digest(stream, "sha256").hexdigest()
            after = path.stat()
        if (before.st_size, before.st_mtime_ns, before.st_ino) != (after.st_size, after.st_mtime_ns, after.st_ino):
            raise OSError("Artifact changed during inspection.")
    except OSError as error:
        raise OperationRejected("SURPAC_E410_ARTIFACT_UNAVAILABLE", "Artifact could not be read consistently.",
                                evidence_ref=relative) from error
    return dict(path=relative, sha256=sha, bytes=after.st_size)


def verify_artifact(root, path, expected_sha256, size_bytes=None):
    observed = artifact_fingerprint(root, path)
    if observed["sha256"] != expected_sha256 or (size_bytes is not None and observed["bytes"] != size_bytes):
        raise OperationRejected(SHA_MISMATCH, "Artifact bytes differ from the pinned receipt.", evidence_ref=path)
    return observed


def _verify_dxf_units(root, item, reference):
    declared = reference.dxf_insunits
    path = project_file(root, item.path)
    try:
        with path.open("rb") as stream:
            data = stream.read(MAX_DXF_SIZE + 1)
        header = inspect_dxf_units(data)
    except ValueError as error:
        if declared is None:
            # Legacy or binary formats can still carry an independent SHA pin.
            verify_artifact(root, item.path, item.sha256, item.bytes)
            return
        raise OperationRejected(SPATIAL_REFERENCE_REQUIRED, "The declared DXF header could not be verified.",
                                evidence_ref=item.path) from error
    except OSError as error:
        raise OperationRejected("SURPAC_E410_ARTIFACT_UNAVAILABLE", "The DXF artifact could not be read.",
                                evidence_ref=item.path) from error
    if header["sha256"] != item.sha256 or header["size_bytes"] != item.bytes:
        raise OperationRejected(SHA_MISMATCH, "Artifact bytes differ from the pinned receipt.", evidence_ref=item.path)
    code = header["insunits_code"]
    expected_unit = {"metre": {6}, "foot": {2, 21}}.get(reference.xy_unit)
    if code != declared or (expected_unit is not None and code not in (None, 0) and code not in expected_unit):
        raise OperationRejected("SURPAC_E422_DXF_UNIT_CONFLICT",
                                "The DXF header, observed INSUNITS declaration and XY units must agree.",
                                evidence_ref=item.path)


def _verify_files(root, manifest):
    for unit in manifest.atomic_units:
        for item in unit.files:
            if unit.kind == "dxf_with_crosswalk" and item.path.lower().endswith(".dxf"):
                _verify_dxf_units(root, item, manifest.spatial_reference)
            else:
                verify_artifact(root, item.path, item.sha256, item.bytes)
    transform = manifest.spatial_reference.local_grid_transform
    if transform.parameters_ref:
        verify_artifact(root, transform.parameters_ref, transform.evidence_sha256)


def make_manifest(root, *, spatial_reference, atomic_units, missing_evidence, execution_mode="NATIVE_SURPAC"):
    data = Manifest.model_validate({
        "schema": "geo-icd/v1",
        "producer": {"mcp": "surpac", "version": PRODUCT_VERSION,
                     "surpac_build": "2020-v7.2.22022.0" if execution_mode == "NATIVE_SURPAC" else None,
                     "execution_mode": execution_mode},
        "spatial_reference": spatial_reference,
        "atomic_units": atomic_units,
        "missing_evidence": missing_evidence,
        "consumer_receipt_required": list(RECEIPT_REQUIRED),
    })
    _verify_files(root, data)
    return data.model_dump(by_alias=True)


def write_manifest(root, output, **fields):
    manifest = make_manifest(root, **fields)
    path = project_file(root, output)
    path.parent.mkdir(parents=True, exist_ok=True)
    with interprocess_lock(path.with_suffix(path.suffix + ".lock")):
        if path.exists():
            try:
                matches = json.loads(path.read_bytes()) == manifest
            except (ValueError, OSError):
                matches = False
            if not matches:
                raise OperationRejected("SURPAC_E409_MANIFEST_EXISTS", "Choose a new path for a different manifest.",
                                        evidence_ref=output)
        else:
            atomic_write_json(path, manifest)
        return dict(artifact_fingerprint(root, output), manifest=manifest)


def read_manifest(root, path, expected_sha256):
    full_path = project_file(root, path)
    try:
        raw = full_path.read_bytes()
    except OSError as error:
        raise OperationRejected("SURPAC_E410_ARTIFACT_UNAVAILABLE", "The manifest could not be read.",
                                evidence_ref=path) from error
    if hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise OperationRejected(SHA_MISMATCH, "Manifest bytes differ from the pinned receipt.", evidence_ref=path)
    manifest = Manifest.model_validate(json.loads(raw))
    _verify_files(root, manifest)
    return manifest


def contract_error(error):
    fields = {part for issue in error.errors(include_input=False) for part in issue["loc"]}
    if "xy_unit" in fields:
        return OperationRejected(SPATIAL_REFERENCE_REQUIRED, "Declare a sourced XY unit or explicit unknown.")
    return OperationRejected("SURPAC_E422_GEO_ICD_CONTRACT", "The manifest or receipt failed geo-icd/v1 validation.")


def validate_consumer_receipt(root, manifest_path, manifest_sha256, receipt, *,
                              needs_reprojection=False, needs_measurement=False, reopened_files=None):
    """Reject when manifest, import evidence or spatial reference cannot support the requested use."""
    try:
        receipt = ImportReceipt.model_validate(receipt)
    except ValidationError as issue:
        return dict(status="rejected", rejection_reasons=[contract_error(issue).code])
    payload = receipt.model_dump(by_alias=True, exclude_unset=True)
    if receipt.status == "rejected":
        return payload
    try:
        manifest = read_manifest(root, manifest_path, manifest_sha256)
        if receipt.manifest_sha256 != manifest_sha256:
            raise OperationRejected(SHA_MISMATCH, "The consumer receipt is bound to a different manifest.")
        reference = manifest.spatial_reference
        if ((needs_reprojection or needs_measurement) and reference.xy_unit == "unknown") or (
            needs_reprojection and (not (reference.horizontal_crs_epsg or reference.horizontal_crs_wkt2)
                                    or reference.local_grid_transform.status == "UNKNOWN")
        ):
            raise OperationRejected(SPATIAL_REFERENCE_REQUIRED,
                                    "The requested import requires sourced coordinate units or CRS.")
        evidence = receipt.transform_evidence
        if needs_reprojection and (receipt.transform_applied == "IDENTITY" or evidence is None):
            raise OperationRejected("SURPAC_E422_TRANSFORM_REQUIRED", "Provide SHA-bound evidence for the reprojection.")
        if evidence is not None:
            verify_artifact(root, evidence.path, evidence.sha256)
        required = {f"{unit.unit_id}/{item.role}" for unit in manifest.atomic_units for item in unit.files}
        if set(receipt.reopened_sha256) != required or not receipt.imported_counts:
            raise OperationRejected("SURPAC_E422_RECEIPT_INCOMPLETE", "Supply counts and a reopened SHA for every file role.")
        section_count = sum(unit.kind == "section_atlas" for unit in manifest.atomic_units)
        if section_count and (receipt.imported_counts.get("sections") != section_count or reopened_files is None):
            raise OperationRejected("SURPAC_E422_RECEIPT_INCOMPLETE",
                                    "Supply the atlas sheet count and each reopened artifact path.")
        if reopened_files is not None:
            if not isinstance(reopened_files, dict) or set(reopened_files) != required:
                raise OperationRejected("SURPAC_E422_RECEIPT_INCOMPLETE", "Supply every reopened file path for verification.")
            for role, path in reopened_files.items():
                verify_artifact(root, path, receipt.reopened_sha256[role])
    except OperationRejected as issue:
        return dict(payload, status="rejected", rejection_reasons=[issue.code])
    except ValidationError as issue:
        return dict(payload, status="rejected", rejection_reasons=[contract_error(issue).code])
    except (ValueError, TypeError):
        return dict(payload, status="rejected", rejection_reasons=["SURPAC_E422_GEO_ICD_CONTRACT"])
    return payload
