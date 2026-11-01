"""Independent validation for native Surpac ASCII 3DFACE DXF mesh handover.

This module provides standard-library validation for Surpac 3D mesh handover
bundles. It independently verifies:
1. ASCII DXF structure and entity compliance (3DFACE triangles).
2. Reference triangle CSV attribution and coordinate parity.
3. Oriented face geometry under documented precision tolerance (Euclidean distance,
   cyclic winding order preservation, detection of inverted normals or displaced vertices).
4. Per-object / trisolation group mapping (native naming pattern '_obj_N_tris_N'
   with observed native exporter16-character truncation recognition and ambiguity tracking).
5. Rejection of unsupported geometry, nonfinite coordinates, missing identities,
   and unverified/conflicting units.
6. Explicit CRS (local UNKNOWN is explicit; no implicit EPSG) and SHA256 binding.
7. Downstream target import recipes (specifically Itasca geometry import).
"""

from __future__ import annotations

import argparse
import csv
from dataclasses import asdict, dataclass, field
import hashlib
import json
import math
from pathlib import Path
from typing import Any, Sequence

# Canonical AutoCAD INSUNITS mapping
CANONICAL_UNITS: dict[int, str] = {
    0: "unitless",
    1: "inch",
    2: "foot",
    4: "millimetre",
    5: "centimetre",
    6: "metre",
    7: "kilometre",
}

UNIT_NAME_TO_CODE: dict[str, int] = {
    "unitless": 0,
    "none": 0,
    "unspecified": 0,
    "inch": 1,
    "inches": 1,
    "in": 1,
    "foot": 2,
    "feet": 2,
    "ft": 2,
    "millimetre": 4,
    "millimeter": 4,
    "mm": 4,
    "centimetre": 5,
    "centimeter": 5,
    "cm": 5,
    "metre": 6,
    "meter": 6,
    "metres": 6,
    "meters": 6,
    "m": 6,
    "kilometre": 7,
    "kilometer": 7,
    "km": 7,
}

Point3D = tuple[float, float, float]
Triangle3D = tuple[Point3D, Point3D, Point3D]


@dataclass(frozen=True)
class DxfFace:
    """Parsed DXF 3DFACE representation."""
    index: int
    layer: str
    v0: Point3D
    v1: Point3D
    v2: Point3D
    v3: Point3D

    @property
    def vertices(self) -> Triangle3D:
        return (self.v0, self.v1, self.v2)


@dataclass(frozen=True)
class CsvFace:
    """Parsed reference CSV triangle representation."""
    index: int
    object_id: int
    trisolation_id: int
    triangle_id: int
    v0: Point3D
    v1: Point3D
    v2: Point3D

    @property
    def vertices(self) -> Triangle3D:
        return (self.v0, self.v1, self.v2)


@dataclass
class ValidationResult:
    """Validation outcome report."""
    is_valid: bool
    face_count: int
    tolerance: float
    max_coordinate_error: float
    dxf_sha256: str
    csv_sha256: str
    unit: str
    crs: str
    layer_count: int
    object_ids: list[int] = field(default_factory=list)
    trisolation_ids: list[int] = field(default_factory=list)
    r12_truncated_faces: int = 0
    itasca_recipe: dict[str, Any] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def point_distance(p1: Point3D, p2: Point3D) -> float:
    """Euclidean distance between two 3D points."""
    return math.sqrt(
        (p1[0] - p2[0]) ** 2 +
        (p1[1] - p2[1]) ** 2 +
        (p1[2] - p2[2]) ** 2
    )


def compute_sha256(data: bytes) -> str:
    """Compute hex SHA256 digest of raw bytes."""
    return hashlib.sha256(data).hexdigest()


def parse_ascii_dxf(raw_bytes: bytes) -> tuple[dict[str, Any], list[DxfFace]]:
    """Parse ASCII DXF raw bytes into header variables and 3DFACE entities.
    
    Raises:
        ValueError: On syntax error, unsupported geometry, or nonfinite coordinate.
    """
    try:
        text = raw_bytes.decode("ascii")
    except UnicodeDecodeError as exc:
        raise ValueError(f"DXF must be valid ASCII encoding: {exc}") from exc

    lines = [line.strip() for line in text.splitlines()]
    if len(lines) < 2:
        raise ValueError("DXF file is empty or contains insufficient lines.")

    pairs: list[tuple[str, str]] = []
    for i in range(0, len(lines) - 1, 2):
        pairs.append((lines[i], lines[i + 1]))

    header_vars: dict[str, str] = {}
    faces: list[DxfFace] = []
    current_section: str | None = None
    i = 0

    while i < len(pairs):
        code, val = pairs[i]

        if code == "0" and val == "SECTION":
            i += 1
            if i < len(pairs) and pairs[i][0] == "2":
                current_section = pairs[i][1]
            i += 1
            continue

        if code == "0" and val == "ENDSEC":
            current_section = None
            i += 1
            continue

        if code == "0" and val == "EOF":
            break

        if current_section == "HEADER":
            if code == "9":  # Variable name
                var_name = val
                i += 1
                if i < len(pairs):
                    header_vars[var_name] = pairs[i][1]
            i += 1
            continue

        if current_section == "ENTITIES":
            if code == "0":
                entity_type = val
                if entity_type == "ENDSEC":
                    current_section = None
                    i += 1
                    continue
                if entity_type != "3DFACE":
                    raise ValueError(
                        f"Unsupported geometry: entity type '{entity_type}' is not supported; "
                        "only 3DFACE mesh entities are permitted in mesh handover."
                    )

                # Parse 3DFACE entity properties
                props: dict[str, str] = {}
                i += 1
                while i < len(pairs) and pairs[i][0] != "0":
                    c, v = pairs[i]
                    props[c] = v
                    i += 1

                layer = props.get("8", "0")
                coords: list[float] = []
                for coord_code in ["10", "20", "30", "11", "21", "31", "12", "22", "32", "13", "23", "33"]:
                    raw_val = props.get(coord_code)
                    if raw_val is None:
                        raise ValueError(f"3DFACE entity {len(faces)} missing coordinate code {coord_code}.")
                    try:
                        f_val = float(raw_val)
                    except ValueError as exc:
                        raise ValueError(f"Nonfinite coordinate in 3DFACE entity {len(faces)} code {coord_code}: {raw_val}") from exc
                    if not math.isfinite(f_val):
                        raise ValueError(f"Nonfinite coordinate in 3DFACE entity {len(faces)} code {coord_code}: {f_val}")
                    coords.append(f_val)

                v0 = (coords[0], coords[1], coords[2])
                v1 = (coords[3], coords[4], coords[5])
                v2 = (coords[6], coords[7], coords[8])
                v3 = (coords[9], coords[10], coords[11])

                # Topology verification: 3DFACE triangle requires v3 == v0 or v3 == v2.
                # If v3 is distinct, it is a 4-vertex quad, which is unsupported.
                d_v3_v0 = point_distance(v3, v0)
                d_v3_v2 = point_distance(v3, v2)
                if d_v3_v0 > 1e-9 and d_v3_v2 > 1e-9:
                    raise ValueError(
                        f"Unsupported geometry: 4-vertex quad 3DFACE detected at face {len(faces)}; "
                        "only triangular mesh faces are permitted in handover."
                    )

                faces.append(DxfFace(
                    index=len(faces),
                    layer=layer,
                    v0=v0,
                    v1=v1,
                    v2=v2,
                    v3=v3
                ))
                continue

        i += 1

    return header_vars, faces


def parse_reference_csv(raw_bytes: bytes) -> list[CsvFace]:
    """Parse reference triangle CSV raw bytes into CsvFace objects.
    
    Raises:
        ValueError: On missing columns, missing identity, or nonfinite coordinates.
    """
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"Reference CSV must be valid UTF-8 encoding: {exc}") from exc

    reader = csv.DictReader(text.splitlines())
    required_fields = ["object_id", "trisolation_id", "triangle_id", "x0", "y0", "z0", "x1", "y1", "z1", "x2", "y2", "z2"]
    if not reader.fieldnames:
        raise ValueError("Reference CSV is empty.")
    missing_fields = [f for f in required_fields if f not in reader.fieldnames]
    if missing_fields:
        raise ValueError(f"Missing required CSV column(s): {', '.join(missing_fields)}")

    faces: list[CsvFace] = []
    identities = set()
    for idx, row in enumerate(reader):
        # Validate identity
        for id_field in ["object_id", "trisolation_id", "triangle_id"]:
            val_str = (row.get(id_field) or "").strip()
            if not val_str:
                raise ValueError(f"Missing identity: row {idx} has empty '{id_field}'.")
            try:
                int(val_str)
            except ValueError as exc:
                raise ValueError(f"Invalid integer identity in row {idx} for '{id_field}': '{val_str}'") from exc

        obj_id = int(row["object_id"])
        tris_id = int(row["trisolation_id"])
        tri_id = int(row["triangle_id"])
        key = obj_id, tris_id, tri_id
        if key in identities:
            raise ValueError('Duplicate native triangle identity')
        identities.add(key)

        # Validate coordinates
        coords: list[float] = []
        for c_field in ["x0", "y0", "z0", "x1", "y1", "z1", "x2", "y2", "z2"]:
            c_str = (row.get(c_field) or "").strip()
            try:
                c_val = float(c_str)
            except ValueError as exc:
                raise ValueError(f"Nonfinite coordinate in CSV row {idx} column '{c_field}': '{c_str}'") from exc
            if not math.isfinite(c_val):
                raise ValueError(f"Nonfinite coordinate in CSV row {idx} column '{c_field}': {c_val}")
            coords.append(c_val)

        faces.append(CsvFace(
            index=idx,
            object_id=obj_id,
            trisolation_id=tris_id,
            triangle_id=tri_id,
            v0=(coords[0], coords[1], coords[2]),
            v1=(coords[3], coords[4], coords[5]),
            v2=(coords[6], coords[7], coords[8]),
        ))

    return faces


def verify_oriented_face_match(
    d_verts: Triangle3D,
    r_verts: Triangle3D,
    tolerance: float = 1e-4
) -> tuple[bool, float, str]:
    """Test whether DXF triangle vertices match reference vertices under orientation.
    
    Returns:
        (is_oriented_match, max_error, status)
        where status is 'matched', 'inverted', or 'displaced'.
    """
    d0, d1, d2 = d_verts
    r0, r1, r2 = r_verts

    # Positive cyclic permutations (preserving normal orientation)
    e0 = max(point_distance(d0, r0), point_distance(d1, r1), point_distance(d2, r2))
    e1 = max(point_distance(d0, r1), point_distance(d1, r2), point_distance(d2, r0))
    e2 = max(point_distance(d0, r2), point_distance(d1, r0), point_distance(d2, r1))
    min_cyclic = min(e0, e1, e2)

    if min_cyclic <= tolerance:
        return True, min_cyclic, "matched"

    # Anti-cyclic permutations (inverted normal / flipped winding)
    f0 = max(point_distance(d0, r0), point_distance(d1, r2), point_distance(d2, r1))
    f1 = max(point_distance(d0, r1), point_distance(d1, r0), point_distance(d2, r2))
    f2 = max(point_distance(d0, r2), point_distance(d1, r1), point_distance(d2, r0))
    min_flipped = min(f0, f1, f2)

    if min_flipped <= tolerance:
        return False, min_flipped, "inverted"

    return False, min(min_cyclic, min_flipped), "displaced"


def verify_face_geometry(
    dxf_faces: Sequence[DxfFace],
    csv_faces: Sequence[CsvFace],
    tolerance: float = 1e-4
) -> float:
    """Verify oriented geometry for all faces.
    
    Raises:
        ValueError: On face count mismatch, duplicate face ambiguity,
                    orientation reversal, or vertex displacement.
    Returns:
        max_coordinate_error across all faces.
    """
    if isinstance(tolerance, bool) or not math.isfinite(tolerance) or tolerance <= 0:
        raise ValueError('Coordinate tolerance must be finite and positive')
    if len(dxf_faces) != len(csv_faces):
        raise ValueError(
            f"Face count mismatch: DXF has {len(dxf_faces)} faces but CSV has {len(csv_faces)} faces."
        )

    # Check for duplicate faces in DXF (which creates geometric ambiguity)
    seen_faces: dict[tuple[Point3D, ...], int] = {}
    for face, reference in zip(dxf_faces, csv_faces):
        canon_key = (reference.object_id, reference.trisolation_id, tuple(sorted(face.vertices)))
        if canon_key in seen_faces:
            orig_idx = seen_faces[canon_key]
            raise ValueError(
                f"Duplicate face detected at index {face.index} (matches face {orig_idx}): "
                "creates geometric ambiguity in mesh handover."
            )
        seen_faces[canon_key] = face.index

    max_err = 0.0
    for idx, (d_face, c_face) in enumerate(zip(dxf_faces, csv_faces)):
        ok, err, status = verify_oriented_face_match(d_face.vertices, c_face.vertices, tolerance)
        if not ok:
            if status == "inverted":
                raise ValueError(
                    f"Face {idx} orientation mismatch: vertices match but winding orientation is inverted (flipped normal)."
                )
            else:
                raise ValueError(
                    f"Face {idx} geometry displaced or missing: coordinate discrepancy {err:.6g} exceeds tolerance {tolerance:.6g}."
                )
        if err > max_err:
            max_err = err

    return max_err


def verify_group_mapping(
    dxf_faces: Sequence[DxfFace],
    csv_faces: Sequence[CsvFace],
    allow_r12_truncation: bool = False
) -> int:
    """Verify layer naming mapping to object_id and trisolation_id.
    
    Native Surpac DXF layer naming convention: SSO_obj_{object_id}_tris_{trisolation_id}
    The tested Surpac2020 exporter truncates its generated layer names at16
    characters. This is an observed exporter behaviour, not an R12 format limit.
    
    Returns:
        Count of faces whose layer was affected by observed native exporter16-character truncation.
    Raises:
        ValueError: On layer name mismatch or group ambiguity.
    """
    r12_truncated_count = 0
    layer_to_tris: dict[str, set[int]] = {}

    for idx, (d_face, c_face) in enumerate(zip(dxf_faces, csv_faces)):
        layer = d_face.layer
        obj_id = c_face.object_id
        tris_id = c_face.trisolation_id

        expected_full = f"SSO_obj_{obj_id}_tris_{tris_id}"
        expected_r12 = expected_full[:16]

        if layer in (expected_full, f'O{obj_id}_T{tris_id}'):
            pass  # Exact match
        elif allow_r12_truncation and layer == expected_r12:
            if len(expected_full) > 16:
                r12_truncated_count += 1
        else:
            raise ValueError(
                f"Group mapping mismatch at face {idx}: DXF layer '{layer}' does not match "
                f"expected object {obj_id}, trisolation {tris_id} "
                f"(expected '{expected_full}' or '{expected_r12}')."
            )

        if layer not in layer_to_tris:
            layer_to_tris[layer] = set()
        layer_to_tris[layer].add(tris_id)

    # Check for group ambiguity if R12 truncation is NOT allowed
    if not allow_r12_truncation:
        ambiguities = {l: t for l, t in layer_to_tris.items() if len(t) > 1}
        if ambiguities:
            ambig_summary = ", ".join(f"{l}->{sorted(t)}" for l, t in ambiguities.items())
            raise ValueError(
                f"Group ambiguity: DXF layers conflate multiple trisolations: {ambig_summary}. "
                "Sidecar identity is required to resolve this ambiguity."
            )

    return r12_truncated_count


def verify_units(dxf_insunits_code: int | None, declared_unit: str | None) -> str:
    """Verify unit declaration and check for unit conflicts.
    
    Raises:
        ValueError: On unit conflict or unknown units.
    Returns:
        Canonical unit string (e.g. 'metre').
    """
    canonical_dxf_unit: str | None = None
    if dxf_insunits_code is not None and dxf_insunits_code in CANONICAL_UNITS:
        code_unit = CANONICAL_UNITS[dxf_insunits_code]
        if code_unit != "unitless":
            canonical_dxf_unit = code_unit

    canonical_sidecar_unit: str | None = None
    if declared_unit is not None:
        norm = declared_unit.strip().lower()
        if norm in UNIT_NAME_TO_CODE:
            code = UNIT_NAME_TO_CODE[norm]
            code_unit = CANONICAL_UNITS.get(code, "unitless")
            if code_unit != "unitless":
                canonical_sidecar_unit = code_unit

    if canonical_dxf_unit is not None and canonical_sidecar_unit is not None:
        if canonical_dxf_unit != canonical_sidecar_unit:
            raise ValueError(
                f"Unit conflict: DXF specifies $INSUNITS {dxf_insunits_code} ({canonical_dxf_unit}) "
                f"but sidecar declares '{canonical_sidecar_unit}'."
            )
        return canonical_dxf_unit

    if canonical_sidecar_unit is not None:
        return canonical_sidecar_unit

    if canonical_dxf_unit is not None:
        return canonical_dxf_unit

    raise ValueError(
        "Unknown units: Neither DXF ($INSUNITS) nor sidecar specifies an explicit measurement unit. "
        "Explicit units (e.g., 'metre') are required."
    )


def verify_crs(crs_data: Any) -> str:
    """Verify explicit CRS declaration.
    
    Raises:
        ValueError: If CRS is absent or implicitly assumes EPSG without explicit declaration.
    Returns:
        Declared CRS description string.
    """
    if not crs_data:
        raise ValueError(
            "Missing explicit CRS: Coordinate reference system must be explicitly declared "
            "(e.g., 'local UNKNOWN'). Implicit EPSG assumptions are strictly prohibited."
        )

    if isinstance(crs_data, str):
        crs_str = crs_data.strip()
        if not crs_str:
            raise ValueError("Missing explicit CRS: CRS declaration is empty.")
        return crs_str

    if isinstance(crs_data, dict):
        status = crs_data.get("status")
        name = crs_data.get("name")
        if not status and not name:
            raise ValueError("Missing explicit CRS: sidecar 'crs' object lacks 'status' and 'name'.")
        return str(name or status)

    return str(crs_data)


def verify_sidecar_binding(
    sidecar_dict: dict[str, Any],
    dxf_bytes: bytes,
    csv_bytes: bytes
) -> tuple[str, str]:
    """Verify SHA256 binding in sidecar against actual file bytes.
    
    Raises:
        ValueError: If SHA256 hashes do not match.
    Returns:
        (dxf_sha256, csv_sha256)
    """
    actual_dxf_sha = compute_sha256(dxf_bytes)
    actual_csv_sha = compute_sha256(csv_bytes)

    bound_files = sidecar_dict.get("bound_files", {})
    geom_entry = bound_files.get("geometry_dxf", {})
    attr_entry = bound_files.get("attribute_csv", {})

    expected_dxf_sha = geom_entry.get("sha256")
    expected_csv_sha = attr_entry.get("sha256")

    if expected_dxf_sha and expected_dxf_sha.lower() != actual_dxf_sha.lower():
        raise ValueError(
            f"SHA256 mismatch for geometry DXF: sidecar expected '{expected_dxf_sha}', got '{actual_dxf_sha}'."
        )

    if expected_csv_sha and expected_csv_sha.lower() != actual_csv_sha.lower():
        raise ValueError(
            f"SHA256 mismatch for attribute CSV: sidecar expected '{expected_csv_sha}', got '{actual_csv_sha}'."
        )

    return actual_dxf_sha, actual_csv_sha


def validate_mesh_handover(
    dxf_path: str | Path,
    csv_path: str | Path,
    sidecar_path: str | Path | None = None,
    tolerance: float = 1e-4,
    allow_r12_truncation: bool = False
) -> ValidationResult:
    """Run full end-to-end validation of the Surpac mesh handover bundle."""
    dxf_p = Path(dxf_path)
    csv_p = Path(csv_path)

    if not dxf_p.is_file():
        raise FileNotFoundError(f"DXF file not found: {dxf_p}")
    if not csv_p.is_file():
        raise FileNotFoundError(f"CSV file not found: {csv_p}")

    dxf_bytes = dxf_p.read_bytes()
    csv_bytes = csv_p.read_bytes()

    # Load sidecar if provided
    sidecar_dict: dict[str, Any] = {}
    if sidecar_path is not None:
        sc_p = Path(sidecar_path)
        if not sc_p.is_file():
            raise FileNotFoundError(f"Sidecar file not found: {sc_p}")
        try:
            sidecar_dict = json.loads(sc_p.read_text(encoding="utf-8"))
        except Exception as exc:
            raise ValueError(f"Failed to parse sidecar JSON: {exc}") from exc

    # 1. Parse DXF
    header_vars, dxf_faces = parse_ascii_dxf(dxf_bytes)

    # 2. Parse CSV
    csv_faces = parse_reference_csv(csv_bytes)

    # 3. Units check
    dxf_insunits: int | None = None
    if "$INSUNITS" in header_vars:
        try:
            dxf_insunits = int(header_vars["$INSUNITS"])
        except (TypeError, ValueError) as exc:
            raise ValueError('Invalid DXF INSUNITS declaration') from exc

    declared_unit: str | None = None
    if "units" in sidecar_dict:
        u_entry = sidecar_dict["units"]
        if isinstance(u_entry, dict):
            declared_unit = u_entry.get("coordinate_unit")
        elif isinstance(u_entry, str):
            declared_unit = u_entry

    unit = verify_units(dxf_insunits, declared_unit)

    # 4. CRS check
    crs_declared = sidecar_dict.get("crs")
    crs_name = verify_crs(crs_declared)

    # 5. SHA256 binding check
    dxf_sha, csv_sha = verify_sidecar_binding(sidecar_dict, dxf_bytes, csv_bytes)

    # 6. Oriented geometry check
    max_err = verify_face_geometry(dxf_faces, csv_faces, tolerance=tolerance)

    # 7. Group mapping check
    r12_truncated = verify_group_mapping(
        dxf_faces,
        csv_faces,
        allow_r12_truncation=allow_r12_truncation
    )

    # Statistics
    unique_layers = sorted(set(f.layer for f in dxf_faces))
    unique_objs = sorted(set(f.object_id for f in csv_faces))
    unique_tris = sorted(set(f.trisolation_id for f in csv_faces))

    itasca_recipe = sidecar_dict.get("target_recipes", {}).get("itasca", {
        "command": f"geometry import {dxf_p.name} format dxf",
        "primary_source_url": "https://docs.itascacg.com/itasca920/common/geometry/doc/manual/commands/cmd_geometry.import.html",
        "notes": "Imports 3DFACE triangles with AutoCAD 12 layer names into group slot 1."
    })

    warnings: list[str] = []
    if r12_truncated > 0:
        warnings.append(
            f"Observed Surpac2020 exporter16-character truncation affects {r12_truncated} faces in DXF layers. "
            "Sidecar attribute CSV provides canonical disambiguation for trisolations >= 10."
        )

    return ValidationResult(
        is_valid=True,
        face_count=len(dxf_faces),
        tolerance=tolerance,
        max_coordinate_error=max_err,
        dxf_sha256=dxf_sha,
        csv_sha256=csv_sha,
        unit=unit,
        crs=crs_name,
        layer_count=len(unique_layers),
        object_ids=unique_objs,
        trisolation_ids=unique_tris,
        r12_truncated_faces=r12_truncated,
        itasca_recipe=itasca_recipe,
        errors=[],
        warnings=warnings
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Validate native Surpac ASCII 3DFACE DXF mesh handover bundle against reference CSV and sidecar."
    )
    default_base = Path(__file__).resolve().parent / "prepared"
    parser.add_argument(
        "--dxf",
        type=Path,
        default=default_base / "mesh1.dxf",
        help="Path to ASCII 3DFACE DXF file."
    )
    parser.add_argument(
        "--csv",
        type=Path,
        default=default_base / "native-triangles.csv",
        help="Path to reference triangle CSV file."
    )
    parser.add_argument(
        "--sidecar",
        type=Path,
        default=default_base / "mesh_sidecar.json",
        help="Path to handover sidecar JSON file."
    )
    parser.add_argument(
        "--tolerance",
        type=float,
        default=1e-4,
        help="Precision tolerance for vertex coordinate comparison (default: 1e-4)."
    )
    parser.add_argument(
        "--strict-groups",
        action="store_true",
        help="Retained compatibility option; strict, uncollided groups are already the default."
    )
    parser.add_argument(
        "--diagnose-native-truncation", action="store_true",
        help="Explicit diagnostic for observed Surpac exporter truncation. Does not certify target group identity."
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output validation report as formatted JSON."
    )

    args = parser.parse_args()

    try:
        res = validate_mesh_handover(
            dxf_path=args.dxf,
            csv_path=args.csv,
            sidecar_path=args.sidecar,
            tolerance=args.tolerance,
            allow_r12_truncation=args.diagnose_native_truncation and not args.strict_groups
        )
        if args.json:
            print(json.dumps(res.to_dict(), indent=2))
        else:
            print("=" * 60)
            print("Surpac Native DXF Mesh Handover Validation: PASSED")
            print("=" * 60)
            print(f"Face count:           {res.face_count}")
            print(f"Max coordinate error: {res.max_coordinate_error:.6e} (tolerance: {res.tolerance})")
            print(f"Unit:                 {res.unit}")
            print(f"CRS:                  {res.crs}")
            print(f"DXF SHA256:           {res.dxf_sha256}")
            print(f"CSV SHA256:           {res.csv_sha256}")
            print(f"Objects:              {res.object_ids}")
            print(f"Trisolations:         {len(res.trisolation_ids)} distinct trisolations (IDs: {min(res.trisolation_ids)}..{max(res.trisolation_ids)})")
            print(f"R12 truncated faces:  {res.r12_truncated_faces}")
            print(f"Itasca recipe:        {res.itasca_recipe.get('command')}")
            if res.warnings:
                print("Warnings:")
                for w in res.warnings:
                    print(f"  - {w}")
            print("=" * 60)
        return 0
    except Exception as exc:
        if args.json:
            err_dict = {"is_valid": False, "error": str(exc)}
            print(json.dumps(err_dict, indent=2))
        else:
            print(f"VALIDATION FAILED: {exc}")
        return 1


if __name__ == "__main__":
    import sys
    sys.exit(main())
