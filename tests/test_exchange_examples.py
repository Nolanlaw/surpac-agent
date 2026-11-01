"""Unit and integration tests for Surpac native DXF mesh handover example."""

from __future__ import annotations

import csv
import json
from pathlib import Path
import sys
import unittest

# Ensure examples/exchange is importable
REPO_ROOT = Path(__file__).resolve().parents[1]
EXCHANGE_DIR = REPO_ROOT / "examples" / "exchange"
sys.path.insert(0, str(EXCHANGE_DIR))

from validate_mesh_handover import (
    CANONICAL_UNITS,
    CsvFace,
    DxfFace,
    ValidationResult,
    compute_sha256,
    parse_ascii_dxf,
    parse_reference_csv,
    validate_mesh_handover,
    verify_crs,
    verify_face_geometry,
    verify_group_mapping,
    verify_oriented_face_match,
    verify_sidecar_binding,
    verify_units,
)


class TestExchangeExamples(unittest.TestCase):
    """Test suite for native DXF mesh handover validation."""

    def setUp(self) -> None:
        self.dxf_path = EXCHANGE_DIR / "native.dxf"
        self.csv_path = EXCHANGE_DIR / "native-triangles.csv"
        self.sidecar_path = EXCHANGE_DIR / "mesh_handover_sidecar.json"

        self.assertTrue(self.dxf_path.is_file(), f"Missing DXF fixture: {self.dxf_path}")
        self.assertTrue(self.csv_path.is_file(), f"Missing CSV fixture: {self.csv_path}")
        self.assertTrue(self.sidecar_path.is_file(), f"Missing sidecar fixture: {self.sidecar_path}")

        self.dxf_bytes = self.dxf_path.read_bytes()
        self.csv_bytes = self.csv_path.read_bytes()
        self.sidecar_dict = json.loads(self.sidecar_path.read_text(encoding="utf-8"))

    def test_actual_supplied_native_dxf_reference_matches(self) -> None:
        """Verify the actual supplied native DXF, reference CSV, and sidecar match completely."""
        res = validate_mesh_handover(
            dxf_path=self.dxf_path,
            csv_path=self.csv_path,
            sidecar_path=self.sidecar_path,
            tolerance=1e-4,
            allow_r12_truncation=True
        )

        self.assertTrue(res.is_valid)
        self.assertEqual(res.face_count, 1024)
        self.assertEqual(res.max_coordinate_error, 0.0)
        self.assertEqual(res.unit, "metre")
        self.assertEqual(res.crs, "local UNKNOWN")
        self.assertEqual(res.dxf_sha256, "781f3074ddb3746778d0e6fd137422baa81e0666d627b2558c43bb3ebb71a796")
        self.assertEqual(res.csv_sha256, "c41e1afca8c8d37dcd8108575e8b57d1e3cfe48dee4bffe1fc1e06c492fd164f")
        self.assertEqual(res.object_ids, [1])
        self.assertEqual(len(res.trisolation_ids), 64)
        self.assertEqual(res.r12_truncated_faces, 880)
        self.assertEqual(res.layer_count, 9)
        self.assertEqual(len(res.errors), 0)
        self.assertEqual(len(res.warnings), 1)

    def test_displaced_face_rejected(self) -> None:
        """Verify that any displaced face geometry exceeding tolerance is rejected."""
        # Mutate coordinate of face 0 by 0.05 m
        mutated_dxf = self.dxf_bytes.replace(b"2001.288\r\n", b"2001.338\r\n", 2)
        _, mutated_faces = parse_ascii_dxf(mutated_dxf)
        csv_faces = parse_reference_csv(self.csv_bytes)

        with self.assertRaisesRegex(ValueError, "geometry displaced or missing.*exceeds tolerance"):
            verify_face_geometry(mutated_faces, csv_faces, tolerance=1e-4)

    def test_missing_face_rejected(self) -> None:
        """Verify that a face count mismatch (e.g. missing face) is rejected."""
        _, dxf_faces = parse_ascii_dxf(self.dxf_bytes)
        csv_faces = parse_reference_csv(self.csv_bytes)

        # Drop the last face from DXF
        truncated_dxf_faces = dxf_faces[:-1]
        with self.assertRaisesRegex(ValueError, "Face count mismatch"):
            verify_face_geometry(truncated_dxf_faces, csv_faces, tolerance=1e-4)

    def test_inverted_orientation_rejected(self) -> None:
        """Verify that reversed vertex winding order (inverted normal) is detected and rejected."""
        v0 = (1000.0, 2000.0, 100.0)
        v1 = (1010.0, 2000.0, 100.0)
        v2 = (1005.0, 2010.0, 105.0)

        # Normal oriented match
        ok, err, status = verify_oriented_face_match((v0, v1, v2), (v0, v1, v2))
        self.assertTrue(ok)
        self.assertEqual(status, "matched")

        # Cyclic shift (v1, v2, v0) preserves orientation
        ok_shift, err_shift, status_shift = verify_oriented_face_match((v1, v2, v0), (v0, v1, v2))
        self.assertTrue(ok_shift)
        self.assertEqual(status_shift, "matched")

        # Inverted winding: swap v1 and v2
        ok_inv, err_inv, status_inv = verify_oriented_face_match((v0, v2, v1), (v0, v1, v2))
        self.assertFalse(ok_inv)
        self.assertEqual(status_inv, "inverted")

        # When tested through verify_face_geometry
        _, dxf_faces = parse_ascii_dxf(self.dxf_bytes)
        csv_faces = parse_reference_csv(self.csv_bytes)
        inverted_face_0 = DxfFace(
            index=0,
            layer=dxf_faces[0].layer,
            v0=dxf_faces[0].v0,
            v1=dxf_faces[0].v2,  # Swapped v1 and v2
            v2=dxf_faces[0].v1,
            v3=dxf_faces[0].v0
        )
        mutated_faces = [inverted_face_0] + dxf_faces[1:]
        with self.assertRaisesRegex(ValueError, "orientation mismatch.*winding orientation is inverted"):
            verify_face_geometry(mutated_faces, csv_faces, tolerance=1e-4)

    def test_duplicate_face_ambiguity_rejected(self) -> None:
        """Verify that duplicate faces creating topological ambiguity are rejected."""
        _, dxf_faces = parse_ascii_dxf(self.dxf_bytes)
        # Duplicate face 0
        dup_face = DxfFace(
            index=len(dxf_faces),
            layer=dxf_faces[0].layer,
            v0=dxf_faces[0].v0,
            v1=dxf_faces[0].v1,
            v2=dxf_faces[0].v2,
            v3=dxf_faces[0].v3
        )
        faces_with_dup = dxf_faces + [dup_face]
        csv_faces = parse_reference_csv(self.csv_bytes) + [parse_reference_csv(self.csv_bytes)[0]]

        with self.assertRaisesRegex(ValueError, "Duplicate face detected.*creates geometric ambiguity"):
            verify_face_geometry(faces_with_dup, csv_faces, tolerance=1e-4)

    def test_group_ambiguity_and_mismatch(self) -> None:
        """Verify group mapping mismatch and strict group ambiguity rejection."""
        _, dxf_faces = parse_ascii_dxf(self.dxf_bytes)
        csv_faces = parse_reference_csv(self.csv_bytes)

        # Mismatch test: change face 0 layer to an unrelated group
        mutated_layer_face = DxfFace(
            index=0,
            layer="SSO_obj_99_tris_99",
            v0=dxf_faces[0].v0,
            v1=dxf_faces[0].v1,
            v2=dxf_faces[0].v2,
            v3=dxf_faces[0].v3
        )
        mutated_faces = [mutated_layer_face] + dxf_faces[1:]
        with self.assertRaisesRegex(ValueError, "Group mapping mismatch at face 0"):
            verify_group_mapping(mutated_faces, csv_faces, allow_r12_truncation=True)

        # Strict mode test: disallow R12 truncation; face 144 (trisolation 10) must fail
        with self.assertRaisesRegex(ValueError, "Group mapping mismatch at face 144"):
            verify_group_mapping(dxf_faces, csv_faces, allow_r12_truncation=False)

    def test_unit_conflict_rejected(self) -> None:
        """Verify that conflicting units between DXF and sidecar are rejected."""
        # DXF declares millimetre ($INSUNITS 4) while sidecar declares metre
        with self.assertRaisesRegex(ValueError, "Unit conflict.*DXF specifies.*4.*sidecar declares 'metre'"):
            verify_units(dxf_insunits_code=4, declared_unit="metre")

    def test_unknown_units_rejected(self) -> None:
        """Verify that missing/unspecified units are rejected."""
        with self.assertRaisesRegex(ValueError, "Unknown units"):
            verify_units(dxf_insunits_code=None, declared_unit=None)

        with self.assertRaisesRegex(ValueError, "Unknown units"):
            verify_units(dxf_insunits_code=0, declared_unit="unitless")

    def test_nonfinite_values_in_dxf_rejected(self) -> None:
        """Verify that NaN or Inf in DXF coordinates is rejected."""
        nan_dxf = self.dxf_bytes.replace(b"2001.288\r\n", b"NaN\r\n", 1)
        with self.assertRaisesRegex(ValueError, "Nonfinite coordinate in 3DFACE"):
            parse_ascii_dxf(nan_dxf)

        inf_dxf = self.dxf_bytes.replace(b"2001.288\r\n", b"Infinity\r\n", 1)
        with self.assertRaisesRegex(ValueError, "Nonfinite coordinate in 3DFACE"):
            parse_ascii_dxf(inf_dxf)

    def test_nonfinite_values_in_csv_rejected(self) -> None:
        """Verify that NaN or Inf in CSV coordinates is rejected."""
        nan_csv = self.csv_bytes.replace(b"2001.288", b"nan", 1)
        with self.assertRaisesRegex(ValueError, "Nonfinite coordinate in CSV"):
            parse_reference_csv(nan_csv)

        inf_csv = self.csv_bytes.replace(b"2001.288", b"inf", 1)
        with self.assertRaisesRegex(ValueError, "Nonfinite coordinate in CSV"):
            parse_reference_csv(inf_csv)

    def test_unsupported_geometry_entity_rejected(self) -> None:
        """Verify that non-3DFACE entities in DXF are rejected as unsupported geometry."""
        line_entity = (
            b"0\r\nLINE\r\n"
            b"8\r\n0\r\n"
            b"10\r\n0.0\r\n20\r\n0.0\r\n30\r\n0.0\r\n"
            b"11\r\n1.0\r\n21\r\n1.0\r\n31\r\n1.0\r\n"
        )
        dxf_with_line = self.dxf_bytes.replace(
            b"SECTION\r\n2\r\nENTITIES\r\n",
            b"SECTION\r\n2\r\nENTITIES\r\n" + line_entity
        )
        with self.assertRaisesRegex(ValueError, "Unsupported geometry: entity type 'LINE' is not supported"):
            parse_ascii_dxf(dxf_with_line)

    def test_unsupported_quad_geometry_rejected(self) -> None:
        """Verify that 4-vertex quad 3DFACE entities are rejected."""
        # In native DXF, vertex 3 (13, 23, 33) is identical to vertex 0 (10, 20, 30)
        # Modify vertex 3 to be a distinct point forming a quad:
        quad_dxf = self.dxf_bytes.replace(
            b"13\r\n1000\r\n23\r\n2001.288\r\n33\r\n100\r\n",
            b"13\r\n1050\r\n23\r\n2050.000\r\n33\r\n120\r\n",
            1
        )
        with self.assertRaisesRegex(ValueError, "Unsupported geometry: 4-vertex quad 3DFACE detected"):
            parse_ascii_dxf(quad_dxf)

    def test_missing_identity_rejected(self) -> None:
        """Verify that CSV rows missing object_id, trisolation_id, or triangle_id are rejected."""
        # Remove object_id in first row
        csv_text = self.csv_bytes.decode("utf-8")
        lines = csv_text.splitlines()
        # Header is line 0. Line 1: '1,1,1,1000,...' -> replace '1,1,1' with ',1,1'
        lines[1] = lines[1].replace("1,1,1", ",1,1", 1)
        mutated_csv = "\n".join(lines).encode("utf-8")

        with self.assertRaisesRegex(ValueError, "Missing identity: row 0 has empty 'object_id'"):
            parse_reference_csv(mutated_csv)

    def test_explicit_crs_required(self) -> None:
        """Verify that explicit CRS declaration is required and implicit EPSG is rejected."""
        # Empty CRS
        with self.assertRaisesRegex(ValueError, "Missing explicit CRS"):
            verify_crs(None)

        with self.assertRaisesRegex(ValueError, "Missing explicit CRS"):
            verify_crs("")

        with self.assertRaisesRegex(ValueError, "Missing explicit CRS"):
            verify_crs({})

        # Valid explicit declaration
        self.assertEqual(verify_crs("local UNKNOWN"), "local UNKNOWN")
        self.assertEqual(verify_crs({"status": "EXPLICIT_LOCAL", "name": "local UNKNOWN"}), "local UNKNOWN")

    def test_sha256_binding_mismatch_rejected(self) -> None:
        """Verify that sidecar SHA256 checksum mismatches are rejected."""
        bad_sidecar = dict(self.sidecar_dict)
        bad_sidecar["bound_files"] = {
            "geometry_dxf": {"sha256": "0000000000000000000000000000000000000000000000000000000000000000"},
            "attribute_csv": {"sha256": "c41e1afca8c8d37dcd8108575e8b57d1e3cfe48dee4bffe1fc1e06c492fd164f"}
        }
        with self.assertRaisesRegex(ValueError, "SHA256 mismatch for geometry DXF"):
            verify_sidecar_binding(bad_sidecar, self.dxf_bytes, self.csv_bytes)

    def test_itasca_recipe_attributes(self) -> None:
        """Verify the Itasca import recipe conforms to primary documentation."""
        recipe = self.sidecar_dict["target_recipes"]["itasca"]
        self.assertEqual(recipe["command"], "geometry import native.dxf format dxf")
        self.assertIn("https://docs.itascacg.com/itasca920/common/geometry/doc/manual/commands/cmd_geometry.import.html", recipe["primary_source_url"])
        self.assertIn("dxf (partial AutoCAD 12)", recipe["supported_formats"])
        self.assertIn("geometry (.geom)", recipe["supported_formats"])
        self.assertIn("stl", recipe["supported_formats"])
        self.assertIn("obj (NOT supported by Itasca geometry import)", recipe["unsupported_formats"])


if __name__ == "__main__":
    unittest.main()
