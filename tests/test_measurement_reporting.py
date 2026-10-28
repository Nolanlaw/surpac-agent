"""The delivered report must preserve unknown units, not merely compute correctly."""
import hashlib
import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tools")]
from mesh_query_mcp import MeasureInput, MeasurementReportInput, measure_xyz
from surpac_bridge.measurement_reporting import (
    calculate_xyz, persist_measurement_report, verify_measurement_report,
)

A = [3.252126002105907, 0.0, 9.344178372332543]
B = [3.2291666666666643, 0.0, 9.375]


class MeasurementTextTests(unittest.TestCase):
    def test_actual_counterexample_has_deterministic_unknown_unit_report(self):
        result = measure_xyz(MeasureInput(point_a=A, point_b=B))
        self.assertAlmostEqual(result["distance_project_units"], 0.038433108329707436, places=15)
        text = result.get("report_text")
        self.assertIsInstance(text, str, "Calculation alone did not provide a reliable report")
        self.assertIn("0.038433108329707", text)
        self.assertIn("项目坐标单位", text)
        self.assertIn("物理单位：未提供", text)
        self.assertIn("坐标轴地理方向：未提供", text)
        self.assertNotIn("38.43 mm", text)
        self.assertNotIn("西向", text)

    def test_known_cartesian_triangle_and_unknown_axes(self):
        result = calculate_xyz([0, 0, 0], [3, 4, 12])
        self.assertEqual(result["distance_project_units"], 13.0)
        self.assertEqual(result["delta_xyz"], [3.0, 4.0, 12.0])
        self.assertEqual(result["physical_unit"], "NOT_PROVIDED")
        self.assertEqual(result["axis_orientation"], "NOT_PROVIDED")

    def test_invalid_numbers_and_overflow_are_rejected(self):
        for point in ([True, 0, 0], [math.inf, 0, 0], [math.nan, 0, 0],
                      ["1", 0, 0], [1, 2], [10**400, 0, 0]):
            with self.subTest(point=point), self.assertRaises(ValueError):
                calculate_xyz(point, [0, 0, 0])
        with self.assertRaises(ValueError):
            calculate_xyz([1e308, 0, 0], [-1e308, 0, 0])
        with self.assertRaises(ValueError):
            calculate_xyz([0, 0, 0], [1.1e308, 1.1e308, 1.1e308])

    def test_caller_cannot_smuggle_an_unsourced_unit(self):
        with self.assertRaises(ValueError):
            MeasurementReportInput(point_a=A, point_b=B, report_id="test", unit="mm")


class MeasurementArtifactTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def create(self):
        return persist_measurement_report(self.root, "measurement-test", A, B)

    def test_actual_saved_report_is_read_back_and_idempotently_reused(self):
        made = self.create()
        self.assertEqual(made["state"], "VERIFIED")
        self.assertFalse(made["reused"])
        actual = (self.root / made["report_artifact"]).read_bytes()
        self.assertEqual(actual.decode("utf8"), made["report_text"])
        self.assertEqual(hashlib.sha256(actual).hexdigest(), made["report_sha256"])
        checked = verify_measurement_report(self.root, made["report_id"], made["input_sha256"])
        self.assertAlmostEqual(checked["measurement"]["distance_project_units"], 0.038433108329707436, places=15)
        self.assertTrue(self.create()["reused"])

    def test_wrong_units_rejected_even_when_adjacent_checksum_is_rewritten(self):
        made = self.create()
        report = self.root / made["report_artifact"]
        report.write_text(made["report_text"].replace("项目坐标单位", "mm"), encoding="utf8")
        receipt = self.root / made["receipt_artifact"]
        tampered = json.loads(receipt.read_bytes())
        tampered["report_sha256"] = hashlib.sha256(report.read_bytes()).hexdigest()
        receipt.write_text(json.dumps(tampered), encoding="utf8")
        with self.assertRaisesRegex(ValueError, "differs"):
            verify_measurement_report(self.root, made["report_id"], made["input_sha256"])

    def test_fabricated_direction_and_distance_are_rejected(self):
        made = self.create()
        report = self.root / made["report_artifact"]
        for wrong in (made["report_text"] + "\n西向移动。\n",
                      made["report_text"].replace("0.038433108329707436", "0.037")):
            report.write_text(wrong, encoding="utf8")
            with self.assertRaisesRegex(ValueError, "differs"):
                verify_measurement_report(self.root, made["report_id"], made["input_sha256"])

    def test_forged_calculation_json_is_recomputed(self):
        made = self.create()
        data = self.root / made["data_artifact"]
        tampered = json.loads(data.read_bytes())
        tampered["measurement"]["distance_project_units"] = 0.037
        data.write_text(json.dumps(tampered), encoding="utf8")
        with self.assertRaisesRegex(ValueError, "differs"):
            verify_measurement_report(self.root, made["report_id"], made["input_sha256"])

    def test_changed_input_binding_and_reused_id_do_not_overwrite(self):
        made = self.create()
        before = (self.root / made["report_artifact"]).read_bytes()
        with self.assertRaisesRegex(ValueError, "binding"):
            persist_measurement_report(self.root, made["report_id"], A, [0, 0, 0])
        with self.assertRaisesRegex(ValueError, "binding"):
            verify_measurement_report(self.root, made["report_id"], "0" * 64)
        self.assertEqual((self.root / made["report_artifact"]).read_bytes(), before)

    def test_partial_existing_output_is_retained(self):
        folder = self.root / "runs/measurement-reports/measurement-test"
        folder.mkdir(parents=True)
        (folder / "report.md").write_text("partial", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "incomplete"):
            self.create()
        self.assertEqual((folder / "report.md").read_text(encoding="utf8"), "partial")

    def test_paths_cannot_escape_the_report_directory(self):
        for report_id in ("../elsewhere", "C:/other", "/other", "", "a/b"):
            with self.subTest(report_id=report_id), self.assertRaises(ValueError):
                persist_measurement_report(self.root, report_id, A, B)


if __name__ == "__main__":
    unittest.main()
