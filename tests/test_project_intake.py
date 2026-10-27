"""TDD behavior tests for Surpac Companion v2.2 project intake."""
from __future__ import annotations

import csv
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

try:
    import openpyxl
    HAS_OPENPYXL = True
except ImportError:
    openpyxl = None
    HAS_OPENPYXL = False

ROOT = Path(__file__).resolve().parents[1]
_TEST_TMP = ROOT / ".tmp"
_TEST_TMP.mkdir(parents=True, exist_ok=True)
os.environ["TEMP"] = str(_TEST_TMP)
os.environ["TMP"] = str(_TEST_TMP)
tempfile.tempdir = str(_TEST_TMP)
sys.path.insert(0, str(ROOT / "src"))

from surpac_bridge.project_intake import (
    assay_value,
    auto_map_columns,
    find_intake_inputs_in_folder,
    get_intake_capabilities,
    inspect_intake,
    load_csv_table,
    load_mapping_config,
    load_xlsx_table,
    normalize_intake,
    resolve_safe_path,
    save_mapping_config,
    sha256_file,
)


class ProjectIntakeTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(dir=_TEST_TMP)
        self.addCleanup(self.temp_dir.cleanup)
        self.project_root = Path(self.temp_dir.name).resolve()
        self.data_dir = self.project_root / "data" / "intake"
        self.data_dir.mkdir(parents=True, exist_ok=True)

    def _create_sample_csv(self, filename: str, rows: list[list[str]], encoding="utf-8") -> Path:
        path = self.data_dir / filename
        with path.open("w", encoding=encoding, newline="") as stream:
            writer = csv.writer(stream)
            writer.writerows(rows)
        return path

    def test_resolve_safe_path(self):
        valid = self.data_dir / "valid.csv"
        valid.write_text("a,b\n1,2", encoding="utf-8")
        self.assertEqual(resolve_safe_path(self.project_root, "data/intake/valid.csv"), valid)

        # Path traversal
        with self.assertRaises(ValueError) as ctx:
            resolve_safe_path(self.project_root, "../outside.csv")
        self.assertIn("traversal", str(ctx.exception).lower())

        # Prohibited segments
        with self.assertRaises(ValueError) as ctx:
            resolve_safe_path(self.project_root, ".git/config")
        self.assertIn("prohibited", str(ctx.exception).lower())

        with self.assertRaises(ValueError) as ctx:
            resolve_safe_path(self.project_root, ".env")
        self.assertIn("prohibited", str(ctx.exception).lower())

        # Nonexistent file
        with self.assertRaises(FileNotFoundError):
            resolve_safe_path(self.project_root, "data/intake/missing.csv")

    def test_load_csv_preserves_text_and_encodings(self):
        # Test leading zero preservation and GB18030 encoding
        rows = [
            ["孔号", "Y坐标", "X坐标", "高程", "终孔深度"],
            ["0001", "3000100.5", "500100.2", "1200.0", "150.0"],
            ["ZK-02", "3000200.0", "500200.0", "1210.0", "120.5"],
        ]
        csv_path = self._create_sample_csv("collar_gb.csv", rows, encoding="gb18030")
        records, headers, encoding = load_csv_table(csv_path)
        self.assertEqual(headers, ["孔号", "Y坐标", "X坐标", "高程", "终孔深度"])
        self.assertEqual(records[0]["孔号"], "0001")
        self.assertEqual(records[1]["孔号"], "ZK-02")
        self.assertIn("gb", encoding.lower())

    @unittest.skipUnless(HAS_OPENPYXL, "openpyxl not installed")
    def test_load_xlsx_preserves_text_and_flags_numeric_hole_id(self):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "collar"
        ws.append(["hole_id", "y", "x", "z", "max_depth"])

        # Row 1: text ID '0001'
        c1 = ws.cell(row=2, column=1)
        c1.number_format = "@"
        c1.value = "0001"
        ws.cell(row=2, column=2, value=3000100.0)
        ws.cell(row=2, column=3, value=500100.0)
        ws.cell(row=2, column=4, value=1200.0)
        ws.cell(row=2, column=5, value=150.0)

        # Row 2: numeric ID 2 (risk of lost leading zeros)
        ws.cell(row=3, column=1, value=2)
        ws.cell(row=3, column=2, value=3000200.0)
        ws.cell(row=3, column=3, value=500200.0)
        ws.cell(row=3, column=4, value=1210.0)
        ws.cell(row=3, column=5, value=120.0)

        xlsx_path = self.data_dir / "collar_test.xlsx"
        wb.save(xlsx_path)

        records, headers, warnings = load_xlsx_table(xlsx_path, sheet_name="collar")
        self.assertEqual(headers, ["hole_id", "y", "x", "z", "max_depth"])
        self.assertEqual(records[0]["hole_id"], "0001")
        self.assertEqual(records[1]["hole_id"], "2")
        # Verify that numeric ID is flagged in warnings
        num_warnings = [w for w in warnings if w.get("rule_id") == "NUMERIC_ID_LEADING_ZERO_RISK"]
        self.assertTrue(len(num_warnings) >= 1)

    @unittest.skipUnless(HAS_OPENPYXL, "openpyxl not installed")
    def test_load_xlsx_formula_cached_missing_flagged(self):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["hole_id", "y", "x", "z", "max_depth"])
        ws.append(["DH01", 3000000.0, 500000.0, 1200.0, "=SUM(100,50)"])
        xlsx_path = self.data_dir / "formula_missing.xlsx"
        wb.save(xlsx_path)

        records, headers, warnings = load_xlsx_table(xlsx_path)
        formula_issues = [w for w in warnings if w.get("rule_id") == "FORMULA_CACHED_MISSING"]
        self.assertTrue(len(formula_issues) >= 1)
        self.assertEqual(formula_issues[0]["severity"], "error")
        # The value should NOT be guessed as 0 or 150
        self.assertIsNone(records[0]["max_depth"])

    def test_auto_mapping_aliases(self):
        raw_headers = ["钻孔编号", "Y坐标", "X坐标", "标高", "终孔深度", "其他备注"]
        mapping, unmapped, ambiguous = auto_map_columns(raw_headers, table="collar")
        self.assertEqual(mapping["钻孔编号"], "hole_id")
        self.assertEqual(mapping["Y坐标"], "y")
        self.assertEqual(mapping["X坐标"], "x")
        self.assertEqual(mapping["标高"], "z")
        self.assertEqual(mapping["终孔深度"], "max_depth")
        self.assertIn("其他备注", unmapped)
        self.assertEqual(ambiguous, [])

    def test_auto_mapping_ambiguity_flagged(self):
        # Both "测深" and "深度" map to "depth" in survey table
        raw_headers = ["钻孔编号", "深度", "测深", "倾角", "方位角"]
        mapping, unmapped, ambiguous = auto_map_columns(raw_headers, table="survey")
        self.assertTrue(any("depth" in amb["target_field"] for amb in ambiguous))
        # Ambiguous target must NOT be blindly mapped to multiple columns
        mapped_targets = list(mapping.values())
        self.assertLessEqual(mapped_targets.count("depth"), 1)

    def test_mapping_config_persistence(self):
        cfg = {
            "mapping": {
                "collar": {"孔号": "hole_id", "东": "x", "北": "y", "高程": "z", "深度": "max_depth"}
            },
            "conventions": {
                "dip_convention": "SURPAC_STANDARD",
                "azimuth_convention": "AZIMUTH_0_360_CW",
                "crs": "EPSG:32650",
                "units": {"coordinates": "m", "assay": "g/t"}
            }
        }
        saved_path = save_mapping_config(self.project_root, cfg)
        self.assertTrue(saved_path.exists())
        loaded = load_mapping_config(self.project_root)
        self.assertEqual(loaded["conventions"]["dip_convention"], "SURPAC_STANDARD")
        self.assertEqual(loaded["mapping"]["collar"]["东"], "x")

    def test_assay_value_parsing(self):
        self.assertEqual(assay_value(""), ("missing", None))
        self.assertEqual(assay_value("   "), ("missing", None))
        self.assertEqual(assay_value("N/A"), ("missing", None))
        self.assertEqual(assay_value("0.0"), ("numeric", 0.0))
        self.assertEqual(assay_value("12.34"), ("numeric", 12.34))
        self.assertEqual(assay_value("<0.02"), ("below_detection", 0.02))
        self.assertEqual(assay_value(">100.0"), ("above_detection", 100.0))

        with self.assertRaises(ValueError):
            assay_value("-1.0")
        with self.assertRaises(ValueError):
            assay_value("<-0.05")
        with self.assertRaises(ValueError):
            assay_value("invalid_grade")

    def test_inspect_intake_validates_clean_csv_dataset(self):
        collar_csv = self._create_sample_csv("collar.csv", [
            ["hole_id", "y", "x", "z", "max_depth"],
            ["DH01", "3000000.0", "500000.0", "1200.0", "100.0"],
            ["DH02", "3000200.0", "500050.0", "1220.0", "80.0"],
        ])
        survey_csv = self._create_sample_csv("survey.csv", [
            ["hole_id", "depth", "dip", "azimuth"],
            ["DH01", "0.0", "-90.0", "0.0"],
            ["DH01", "100.0", "-89.0", "5.0"],
            ["DH02", "0.0", "-75.0", "180.0"],
            ["DH02", "80.0", "-74.0", "182.0"],
        ])
        lith_csv = self._create_sample_csv("lithology.csv", [
            ["hole_id", "sample_id", "from", "to", "lithology"],
            ["DH01", "", "0.0", "20.0", "Overburden"],
            ["DH01", "", "20.0", "100.0", "Basalt"],
            ["DH02", "", "0.0", "80.0", "Granite"],
        ])
        assay_csv = self._create_sample_csv("assay.csv", [
            ["hole_id", "sample_id", "from", "to", "au_raw"],
            ["DH01", "S1", "20.0", "25.0", "1.5"],
            ["DH01", "S2", "25.0", "30.0", "<0.01"],
            ["DH02", "S3", "10.0", "15.0", "0.0"],
        ])

        paths = {
            "collar": "data/intake/collar.csv",
            "survey": "data/intake/survey.csv",
            "lithology": "data/intake/lithology.csv",
            "assay": "data/intake/assay.csv",
        }
        conventions = {
            "dip_convention": "SURPAC_STANDARD",
            "azimuth_convention": "AZIMUTH_0_360_CW",
            "crs": "EPSG:32650",
            "units": {"coordinates": "m", "assay": "g/t"},
        }

        receipt = inspect_intake(self.project_root, paths=paths, conventions=conventions, normalize=True)

        self.assertEqual(receipt["errors"], 0)
        self.assertEqual(receipt["status"], "PASS")
        self.assertEqual(receipt["hole_count"], 2)
        self.assertEqual(receipt["density"], "NOT_PROVIDED")
        self.assertEqual(receipt["analytical_qaqc"], "NOT_EVALUABLE")
        self.assertTrue(receipt["can_proceed_to_native"])
        self.assertTrue(receipt["can_proceed_to_qc"])
        self.assertTrue(receipt["can_proceed_to_modeling"])

        # Check normalized outputs exist in runs/intake/<id>/normalized/
        normalized = receipt["normalized_outputs"]
        self.assertIsNotNone(normalized)
        for tbl in ("collar", "survey", "lithology", "assay"):
            norm_file = self.project_root / normalized[tbl]
            self.assertTrue(norm_file.exists())

    def test_inspect_intake_detects_structural_errors(self):
        collar_csv = self._create_sample_csv("collar_err.csv", [
            ["hole_id", "y", "x", "z", "max_depth"],
            ["DH01", "3000000.0", "500000.0", "1200.0", "100.0"],
            ["DH01", "3000200.0", "500050.0", "1220.0", "80.0"],  # Duplicate collar ID
            ["DH03", "3000300.0", "500100.0", "1230.0", "-10.0"],  # Negative max_depth
        ])
        survey_csv = self._create_sample_csv("survey_err.csv", [
            ["hole_id", "depth", "dip", "azimuth"],
            ["ORPHAN", "0.0", "-90.0", "0.0"],  # Orphan hole
            ["DH01", "120.0", "-90.0", "0.0"],  # Past max_depth (100)
            ["DH01", "50.0", "-90.0", "0.0"],  # Decreasing depth order
            ["DH01", "60.0", "-120.0", "0.0"],  # Dip < -90
            ["DH01", "70.0", "-80.0", "400.0"],  # Azimuth > 360
        ])
        lith_csv = self._create_sample_csv("lith_err.csv", [
            ["hole_id", "sample_id", "from", "to", "lithology"],
            ["DH01", "", "30.0", "20.0", "Basalt"],  # from > to
            ["DH01", "", "20.0", "150.0", "Basalt"],  # past max_depth
        ])
        assay_csv = self._create_sample_csv("assay_err.csv", [
            ["hole_id", "sample_id", "from", "to", "au_raw"],
            ["DH01", "S1", "0.0", "5.0", "-999"],  # negative assay
        ])

        paths = {
            "collar": "data/intake/collar_err.csv",
            "survey": "data/intake/survey_err.csv",
            "lithology": "data/intake/lith_err.csv",
            "assay": "data/intake/assay_err.csv",
        }
        conventions = {"dip_convention": "SURPAC_STANDARD"}

        receipt = inspect_intake(self.project_root, paths=paths, conventions=conventions, normalize=True)

        self.assertEqual(receipt["status"], "FAIL")
        self.assertGreater(receipt["errors"], 5)
        self.assertFalse(receipt["can_proceed_to_native"])
        self.assertIsNone(receipt.get("normalized_outputs"))

        rule_ids = [issue["rule_id"] for issue in receipt["issues"]]
        self.assertIn("COLLAR_KEY", rule_ids)
        self.assertIn("END_DEPTH", rule_ids)
        self.assertIn("ORPHAN_HOLE", rule_ids)
        self.assertIn("SURVEY_DEPTH", rule_ids)
        self.assertIn("SURVEY_ORDER", rule_ids)
        self.assertIn("DIP_RANGE", rule_ids)
        self.assertIn("AZIMUTH_RANGE", rule_ids)
        self.assertIn("INTERVAL_ORDER", rule_ids)
        self.assertIn("ASSAY_VALUE", rule_ids)

    def test_unknown_conventions_block_gates_honestly(self):
        collar_csv = self._create_sample_csv("collar_conv.csv", [
            ["hole_id", "y", "x", "z", "max_depth"],
            ["DH01", "3000000.0", "500000.0", "1200.0", "100.0"],
        ])
        survey_csv = self._create_sample_csv("survey_conv.csv", [
            ["hole_id", "depth", "dip", "azimuth"],
            ["DH01", "0.0", "-90.0", "0.0"],
        ])
        lith_csv = self._create_sample_csv("lith_conv.csv", [
            ["hole_id", "sample_id", "from", "to", "lithology"],
            ["DH01", "", "0.0", "100.0", "Basalt"],
        ])
        assay_csv = self._create_sample_csv("assay_conv.csv", [
            ["hole_id", "sample_id", "from", "to", "au_raw"],
            ["DH01", "S1", "0.0", "10.0", "1.0"],
        ])

        paths = {
            "collar": "data/intake/collar_conv.csv",
            "survey": "data/intake/survey_conv.csv",
            "lithology": "data/intake/lith_conv.csv",
            "assay": "data/intake/assay_conv.csv",
        }

        # Case 1: No conventions provided at all
        receipt_no_conv = inspect_intake(self.project_root, paths=paths, conventions=None)
        self.assertTrue(receipt_no_conv["can_proceed_to_qc"])
        self.assertFalse(receipt_no_conv["can_proceed_to_native"])
        self.assertFalse(receipt_no_conv["can_proceed_to_modeling"])
        self.assertEqual(receipt_no_conv["conventions"]["dip_convention"], "UNKNOWN")
        self.assertEqual(receipt_no_conv["conventions"]["crs"], "UNKNOWN")

        # Case 2: Dip convention confirmed, but CRS unknown
        receipt_dip_only = inspect_intake(
            self.project_root, paths=paths,
            conventions={"dip_convention": "SURPAC_STANDARD"}
        )
        self.assertTrue(receipt_dip_only["can_proceed_to_qc"])
        self.assertFalse(receipt_dip_only["can_proceed_to_native"])
        self.assertFalse(receipt_dip_only["can_proceed_to_modeling"])

        # Case 3: Arbitrary unknown dip convention blocks native database creation
        receipt_bad_dip = inspect_intake(
            self.project_root, paths=paths,
            conventions={"dip_convention": "FOOBAR", "azimuth_convention": "AZIMUTH_0_360_CW"}
        )
        self.assertTrue(receipt_bad_dip["can_proceed_to_qc"])
        self.assertFalse(receipt_bad_dip["can_proceed_to_native"])
        self.assertFalse(receipt_bad_dip["can_proceed_to_modeling"])
        rule_ids_dip = [iss["rule_id"] for iss in receipt_bad_dip["issues"]]
        self.assertIn("UNKNOWN_DIP_CONVENTION", rule_ids_dip)

        # Case 4: Arbitrary unknown azimuth convention blocks native database creation
        receipt_bad_az = inspect_intake(
            self.project_root, paths=paths,
            conventions={"dip_convention": "SURPAC_STANDARD", "azimuth_convention": "FOOBAR"}
        )
        self.assertTrue(receipt_bad_az["can_proceed_to_qc"])
        self.assertFalse(receipt_bad_az["can_proceed_to_native"])
        self.assertFalse(receipt_bad_az["can_proceed_to_modeling"])
        rule_ids_az = [iss["rule_id"] for iss in receipt_bad_az["issues"]]
        self.assertIn("UNKNOWN_AZIMUTH_CONVENTION", rule_ids_az)

    def test_original_files_preserved_immutable(self):
        collar_csv = self._create_sample_csv("collar_immut.csv", [
            ["hole_id", "y", "x", "z", "max_depth"],
            ["DH01", "3000000.0", "500000.0", "1200.0", "100.0"],
        ])
        survey_csv = self._create_sample_csv("survey_immut.csv", [
            ["hole_id", "depth", "dip", "azimuth"],
            ["DH01", "0.0", "-90.0", "0.0"],
        ])
        lith_csv = self._create_sample_csv("lith_immut.csv", [
            ["hole_id", "sample_id", "from", "to", "lithology"],
            ["DH01", "", "0.0", "100.0", "Basalt"],
        ])
        assay_csv = self._create_sample_csv("assay_immut.csv", [
            ["hole_id", "sample_id", "from", "to", "au_raw"],
            ["DH01", "S1", "0.0", "10.0", "1.0"],
        ])

        paths = {
            "collar": "data/intake/collar_immut.csv",
            "survey": "data/intake/survey_immut.csv",
            "lithology": "data/intake/lith_immut.csv",
            "assay": "data/intake/assay_immut.csv",
        }
        conventions = {"dip_convention": "SURPAC_STANDARD"}

        hashes_before = {tbl: sha256_file(self.project_root / p) for tbl, p in paths.items()}
        inspect_intake(self.project_root, paths=paths, conventions=conventions, normalize=True)
        hashes_after = {tbl: sha256_file(self.project_root / p) for tbl, p in paths.items()}

        self.assertEqual(hashes_before, hashes_after)

    def test_bundled_synthetic_samples_self_check(self):
        template_dir = Path(__file__).resolve().parents[1] / "templates" / "drillhole-intake"
        paths = {
            "collar": str(template_dir / "sample_collar.csv"),
            "survey": str(template_dir / "sample_survey.csv"),
            "lithology": str(template_dir / "sample_lithology.csv"),
            "assay": str(template_dir / "sample_assay.csv"),
        }
        conventions = {
            "dip_convention": "SURPAC_STANDARD",
            "azimuth_convention": "AZIMUTH_0_360_CW",
            "crs": "EPSG:32650",
            "units": {"coordinates": "m", "assay": "g/t"},
        }
        # Copy to project root so path containment passes
        proj_template = self.project_root / "templates" / "drillhole-intake"
        shutil.copytree(template_dir, proj_template)
        rel_paths = {
            "collar": "templates/drillhole-intake/sample_collar.csv",
            "survey": "templates/drillhole-intake/sample_survey.csv",
            "lithology": "templates/drillhole-intake/sample_lithology.csv",
            "assay": "templates/drillhole-intake/sample_assay.csv",
        }

        receipt = inspect_intake(self.project_root, paths=rel_paths, conventions=conventions, normalize=True)
        self.assertEqual(receipt["errors"], 0)
        self.assertEqual(receipt["status"], "PASS")
        self.assertEqual(receipt["hole_count"], 3)
        self.assertIn("0003", [row["hole_id"] for row in receipt["previews"]["collar"]["sample_rows"]])

    @unittest.skipUnless(HAS_OPENPYXL, "openpyxl not installed")
    def test_bundled_xlsx_sample_self_check(self):
        template_dir = Path(__file__).resolve().parents[1] / "templates" / "drillhole-intake"
        proj_template = self.project_root / "templates" / "drillhole-intake"
        if not proj_template.exists():
            shutil.copytree(template_dir, proj_template)

        xlsx_rel = "templates/drillhole-intake/sample_drillholes.xlsx"
        paths = {
            "collar": xlsx_rel,
            "survey": xlsx_rel,
            "lithology": xlsx_rel,
            "assay": xlsx_rel,
        }
        conventions = {
            "dip_convention": "SURPAC_STANDARD",
            "azimuth_convention": "AZIMUTH_0_360_CW",
            "crs": "EPSG:32650",
            "units": {"coordinates": "m", "assay": "g/t"},
        }

        receipt = inspect_intake(self.project_root, paths=paths, conventions=conventions, normalize=True)
        self.assertEqual(receipt["errors"], 0)
        self.assertEqual(receipt["status"], "PASS")
        self.assertEqual(receipt["hole_count"], 3)

    def test_unknown_arbitrary_conventions_refused(self):
        collar_csv = self._create_sample_csv("collar_arb.csv", [
            ["hole_id", "y", "x", "z", "max_depth"],
            ["DH01", "3000000.0", "500000.0", "1200.0", "100.0"],
        ])
        survey_csv = self._create_sample_csv("survey_arb.csv", [
            ["hole_id", "depth", "dip", "azimuth"],
            ["DH01", "0.0", "-90.0", "0.0"],
        ])
        lith_csv = self._create_sample_csv("lith_arb.csv", [
            ["hole_id", "sample_id", "from", "to", "lithology"],
            ["DH01", "", "0.0", "100.0", "Basalt"],
        ])
        assay_csv = self._create_sample_csv("assay_arb.csv", [
            ["hole_id", "sample_id", "from", "to", "au_raw"],
            ["DH01", "S1", "0.0", "10.0", "1.0"],
        ])
        paths = {
            "collar": "data/intake/collar_arb.csv",
            "survey": "data/intake/survey_arb.csv",
            "lithology": "data/intake/lith_arb.csv",
            "assay": "data/intake/assay_arb.csv",
        }
        # Arbitrary dip convention
        receipt_bad_dip = inspect_intake(self.project_root, paths=paths, conventions={"dip_convention": "FOOBAR"})
        self.assertTrue(receipt_bad_dip["can_proceed_to_qc"])
        self.assertFalse(receipt_bad_dip["can_proceed_to_native"])
        self.assertFalse(receipt_bad_dip["can_proceed_to_modeling"])
        rule_ids = [i["rule_id"] for i in receipt_bad_dip["issues"]]
        self.assertIn("UNKNOWN_DIP_CONVENTION", rule_ids)

        # Arbitrary distance units
        receipt_bad_units = inspect_intake(
            self.project_root, paths=paths,
            conventions={"dip_convention": "SURPAC_STANDARD", "crs": "EPSG:32608", "units": "BANANAS"}
        )
        self.assertTrue(receipt_bad_units["can_proceed_to_qc"])
        self.assertFalse(receipt_bad_units["can_proceed_to_native"])
        self.assertFalse(receipt_bad_units["can_proceed_to_modeling"])
        rule_ids = [i["rule_id"] for i in receipt_bad_units["issues"]]
        self.assertIn("UNKNOWN_DISTANCE_UNITS", rule_ids)

    def test_source_drift_refused(self):
        collar_csv = self._create_sample_csv("collar_drift.csv", [
            ["hole_id", "y", "x", "z", "max_depth"],
            ["DH01", "3000000.0", "500000.0", "1200.0", "100.0"],
        ])
        survey_csv = self._create_sample_csv("survey_drift.csv", [
            ["hole_id", "depth", "dip", "azimuth"],
            ["DH01", "0.0", "-90.0", "0.0"],
        ])
        lith_csv = self._create_sample_csv("lith_drift.csv", [
            ["hole_id", "sample_id", "from", "to", "lithology"],
            ["DH01", "", "0.0", "100.0", "Basalt"],
        ])
        assay_csv = self._create_sample_csv("assay_drift.csv", [
            ["hole_id", "sample_id", "from", "to", "au_raw"],
            ["DH01", "S1", "0.0", "10.0", "1.0"],
        ])
        paths = {
            "collar": "data/intake/collar_drift.csv",
            "survey": "data/intake/survey_drift.csv",
            "lithology": "data/intake/lith_drift.csv",
            "assay": "data/intake/assay_drift.csv",
        }
        conventions = {"dip_convention": "SURPAC_STANDARD", "azimuth_convention": "AZIMUTH_0_360_CW", "units": "m", "crs": "EPSG:32608"}

        # Initial inspection
        insp_receipt = inspect_intake(self.project_root, paths=paths, conventions=conventions, run_id="insp-drift-01")
        self.assertEqual(insp_receipt["errors"], 0)
        self.assertTrue(insp_receipt["can_proceed_to_native"])

        # Modify collar file to introduce drift
        collar_csv.write_text("hole_id,y,x,z,max_depth\nDH01,3000000.0,500000.0,1200.0,150.0\n", encoding="utf-8")

        # Attempt normalization bound to previous inspection run
        norm_receipt = normalize_intake(
            self.project_root,
            paths=paths,
            inspect_run_id="insp-drift-01",
            run_id="norm-drift-01",
        )
        self.assertEqual(norm_receipt["status"], "FAIL")
        self.assertFalse(norm_receipt["can_proceed_to_native"])
        self.assertIsNone(norm_receipt.get("normalized_outputs"))
        rule_ids = [i["rule_id"] for i in norm_receipt["issues"]]
        self.assertIn("SOURCE_DRIFT_REFUSED", rule_ids)

    def test_run_id_collision_refused(self):
        paths = {
            "collar": "data/intake/collar_c.csv",
            "survey": "data/intake/survey_c.csv",
            "lithology": "data/intake/lith_c.csv",
            "assay": "data/intake/assay_c.csv",
        }
        # Create pre-existing run directory
        collision_dir = self.project_root / "runs" / "intake" / "collide-01"
        collision_dir.mkdir(parents=True, exist_ok=True)

        with self.assertRaises(ValueError) as ctx:
            normalize_intake(self.project_root, paths=paths, run_id="collide-01")
        self.assertIn("RUN_ID_EXISTS", str(ctx.exception))
        canary = collision_dir / "intake_receipt.json"
        canary.write_text("ORIGINAL_RECEIPT", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "RUN_ID_EXISTS"):
            inspect_intake(self.project_root, paths=paths, run_id="collide-01")
        self.assertEqual(canary.read_text(encoding="utf8"), "ORIGINAL_RECEIPT")

    def test_unconfirmed_units_and_azimuth_block_native(self):
        from surpac_bridge.project_intake import validate_intake_data
        report = validate_intake_data({}, {"dip_convention": "SURPAC_STANDARD", "crs": "LOCAL_GRID"})
        self.assertFalse(report["can_proceed_to_native"])
        self.assertEqual(report["conventions"]["azimuth_convention"], "UNKNOWN")

    def test_folder_auto_discovery(self):
        folder = self.project_root / "data" / "autofolder"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "collar.csv").write_text("hole_id,x,y,z,max_depth\nDH01,100,200,300,50\n", encoding="utf-8")
        (folder / "survey.csv").write_text("hole_id,depth,dip,azimuth\nDH01,0,-90,0\n", encoding="utf-8")
        (folder / "lithology.csv").write_text("hole_id,sample_id,from,to,lithology\nDH01,,0,50,Granite\n", encoding="utf-8")
        (folder / "assay.csv").write_text("hole_id,sample_id,from,to,au_raw\nDH01,S1,0,10,0.5\n", encoding="utf-8")

        discovered = find_intake_inputs_in_folder(self.project_root, "data/autofolder")
        self.assertEqual(set(discovered.keys()), {"collar", "survey", "lithology", "assay"})

        receipt = inspect_intake(
            self.project_root,
            folder="data/autofolder",
            conventions={"dip_convention": "SURPAC_STANDARD", "units": "m", "crs": "EPSG:32608"},
        )
        self.assertEqual(receipt["errors"], 0)
        self.assertEqual(receipt["status"], "PASS")
        self.assertEqual(receipt["hole_count"], 1)

    def test_base_metal_columns_are_mapped_and_preserved(self):
        headers = ["孔号", "样号", "从", "至", "cu", "zn", "pb"]
        mapping, unmapped, ambiguous = auto_map_columns(headers, table="assay")
        self.assertEqual({k: mapping.get(k) for k in ("cu", "zn", "pb")},
                         {"cu": "cu", "zn": "zn", "pb": "pb"})
        self.assertEqual(unmapped, [])
        self.assertEqual(ambiguous, [])

    def test_unconverted_conventions_cannot_pass_native_gate(self):
        from surpac_bridge.project_intake import validate_intake_data
        tables = {
            "collar": [{"hole_id": "0001", "x": 100, "y": 200, "z": 300, "max_depth": 50}],
            "survey": [{"hole_id": "0001", "depth": 0, "dip": -60, "azimuth": 20}],
            "lithology": [{"hole_id": "0001", "from": 0, "to": 50, "lithology": "SYNTHETIC"}],
            "assay": [{"hole_id": "0001", "sample_id": "S1", "from": 0, "to": 10, "au_raw": 0}],
        }
        base = dict(dip_convention="SURPAC_STANDARD", azimuth_convention="AZIMUTH_0_360_CW",
                    units="m", crs="LOCAL_GRID")
        self.assertTrue(validate_intake_data(tables, base)["can_proceed_to_native"])
        for delta in ({"units": "ft"}, {"dip_convention": "POSITIVE_DOWN"},
                      {"units": {"coordinates": "m", "depth": "ft"}}):
            with self.subTest(delta=delta):
                result = validate_intake_data(tables, {**base, **delta})
                self.assertTrue(result["can_proceed_to_qc"])
                self.assertFalse(result["can_proceed_to_native"])
                self.assertFalse(result["can_proceed_to_modeling"])
                self.assertIn("NATIVE_CONVENTION_CONVERSION_REQUIRED", result["issues_by_rule"])

    def test_hash_bound_normalization_reuses_inspected_field_mapping(self):
        rows = {
            "collar": [["hole_id", "site_east", "y", "z", "max_depth"], ["0001", 100, 200, 300, 50]],
            "survey": [["hole_id", "depth", "dip", "azimuth"], ["0001", 0, -90, 0]],
            "lithology": [["hole_id", "from", "to", "lithology"], ["0001", 0, 50, "SYNTHETIC"]],
            "assay": [["hole_id", "sample_id", "from", "to", "LabZn"], ["0001", "S1", 0, 10, "<0.02"]],
        }
        paths = {}
        for table, values in rows.items():
            self._create_sample_csv(table + ".csv", values)
            paths[table] = "data/intake/" + table + ".csv"
        inspected = inspect_intake(self.project_root, paths=paths,
            mapping={"collar": {"site_east": "x"}, "assay": {"LabZn": "zn"}},
            conventions=dict(dip_convention="SURPAC_STANDARD", azimuth_convention="AZIMUTH_0_360_CW",
                             units="m", crs="LOCAL_GRID"), run_id="mapped-inspect")
        self.assertTrue(inspected["can_proceed_to_native"])
        normalized = normalize_intake(self.project_root, inspect_run_id="mapped-inspect", run_id="mapped-normalize")
        self.assertIsNotNone(normalized["normalized_outputs"])
        self.assertEqual(normalized["mappings"], inspected["mappings"])
        with (self.project_root / normalized["normalized_outputs"]["assay"]).open(encoding="utf8", newline="") as stream:
            self.assertEqual(next(csv.DictReader(stream))["zn"], "<0.02")

    def test_numeric_zero_and_each_assay_field_are_checked(self):
        from surpac_bridge.project_intake import validate_intake_data
        report = validate_intake_data({
            "collar": [{"hole_id": "0001", "x": 100, "y": 200, "z": 300, "max_depth": 50}],
            "survey": [{"hole_id": "0001", "depth": 0, "dip": -90, "azimuth": 0}],
            "lithology": [{"hole_id": "0001", "from": 0, "to": 50, "lithology": "SYNTHETIC"}],
            "assay": [{"hole_id": "0001", "sample_id": "S1", "from": 0, "to": 10,
                       "au_raw": 0, "cu": None, "zn": "<0.01", "pb": "invalid", "_source_line": 2}],
        }, {"dip_convention": "SURPAC_STANDARD", "azimuth_convention": "AZIMUTH_0_360_CW",
            "units": "m", "crs": "LOCAL_GRID"})
        self.assertEqual(report["assay_value_states"].get("numeric"), 1,
                         "Measured numeric zero must not become missing")
        self.assertEqual(report["assay_value_states"].get("below_detection"), 1)
        self.assertEqual(report["assay_value_states"].get("missing"), 1)
        issue = next(i for i in report["issues"] if i["rule_id"] == "ASSAY_VALUE")
        self.assertEqual((issue["field"], issue["source_line"]), ("pb", 2))
        self.assertFalse(report["can_proceed_to_native"])

    @unittest.skipUnless(HAS_OPENPYXL, "openpyxl not installed")
    def test_missing_formula_end_depth_returns_row_issues_in_full_inspection(self):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "collar"
        ws.append(["hole_id", "x", "y", "z", "max_depth"])
        ws.append(["0001", 100, 200, 300, "=50+50"])
        for name, rows in {
            "survey": [["hole_id", "depth", "dip", "azimuth"], ["0001", 0, -90, 0]],
            "lithology": [["hole_id", "from", "to", "lithology"], ["0001", 0, 100, "SYNTHETIC"]],
            "assay": [["hole_id", "sample_id", "from", "to", "au_raw"], ["0001", "S1", 0, 10, 0]],
        }.items():
            sheet = wb.create_sheet(name)
            for row in rows:
                sheet.append(row)
        path = self.data_dir / "formula_end_depth.xlsx"
        wb.save(path)
        wb.close()
        report = inspect_intake(self.project_root,
                                workbook="data/intake/formula_end_depth.xlsx")
        self.assertFalse(report["can_proceed_to_native"])
        self.assertIn("FORMULA_CACHED_MISSING", report["issues_by_rule"])
        self.assertTrue(any(i["table"] == "collar" and i["field"] == "max_depth"
                            and i["source_line"] == 2 for i in report["issues"]))

    def test_ambiguous_and_missing_columns_flagged(self):
        # Collar missing max_depth
        collar_csv = self._create_sample_csv("collar_missing_col.csv", [
            ["hole_id", "y", "x", "z"],
            ["DH01", "3000000.0", "500000.0", "1200.0"],
        ])
        # Survey with ambiguous depth headers
        survey_csv = self._create_sample_csv("survey_amb_col.csv", [
            ["hole_id", "深度", "测深", "dip", "azimuth"],
            ["DH01", "0.0", "0.0", "-90.0", "0.0"],
        ])
        paths = {
            "collar": "data/intake/collar_missing_col.csv",
            "survey": "data/intake/survey_amb_col.csv",
        }
        receipt = inspect_intake(self.project_root, paths=paths)
        rule_ids = [i["rule_id"] for i in receipt["issues"]]
        self.assertIn("MISSING_REQUIRED_COLUMN", rule_ids)
        self.assertIn("AMBIGUOUS_COLUMN_MAPPING", rule_ids)
        self.assertEqual(receipt["status"], "FAIL")

if __name__ == "__main__":
    unittest.main()
