"""Deterministic failure tests. Native integration evidence lives under runs/."""
import copy
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from surpac_bridge.datasets import assay_value, sha256, validate
from surpac_bridge.native import identifier, process_alive, read_string, verify_native
from surpac_bridge import native

STR = "test,,,\n0,0,0,0,0,0,0\n1,20,100,7,\n1,21,102,8,\n0,0,0,0\n0,0,0,0,END\n"


class ContractTests(unittest.TestCase):
    def make_run(self, root):
        run = root / "runs/r1"
        run.mkdir(parents=True)
        raw = root / "data/raw/b0-string/input.str"
        raw.parent.mkdir(parents=True)
        raw.write_text(STR, encoding="utf-8")
        (root / "data/manifests").mkdir(parents=True)
        (root / "data/manifests/b0-string.json").write_text(json.dumps({"sha256": sha256(raw)}))
        for name in ("input.str", "output.str"):
            (run / name).write_text(STR, encoding="utf-8")
        (run / "roundtrip.tcl").write_text("# UNIT TEST FIXTURE; not a native execution\n")
        (run / "points.csv").write_text("string_id,segment_id,point_index,x,y,z\n1,0,0,100,20,7\n1,0,1,102,21,8\n")
        (run / "native_receipt.tsv").write_text("state\tcompleted\npoint_count\t2\nsegment_count\t1\nstring_count\t1\nreread_point_count\t2\n")
        return run

    def test_asymmetric_xyz_and_nonzero_z(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_run(root)
            result = verify_native(root, "r1")
            self.assertEqual(result["bbox"], {"x": [100, 102], "y": [20, 21], "z": [7, 8]})
            self.assertFalse(result["licence_provenance_verified"])

    def test_axis_swap_cannot_report_success(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            run = self.make_run(root)
            (run / "points.csv").write_text("string_id,segment_id,point_index,x,y,z\n1,0,0,20,100,7\n1,0,1,21,102,8\n")
            with self.assertRaisesRegex(ValueError, "Coordinate error"):
                verify_native(root, "r1")

    def test_fake_completion_without_native_output_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            run = self.make_run(root)
            (run / "output.str").unlink()
            with self.assertRaises(FileNotFoundError):
                verify_native(root, "r1")

    def test_changed_source_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_run(root)
            (root / "data/raw/b0-string/input.str").write_text(STR.replace("100", "101"))
            with self.assertRaisesRegex(ValueError, "frozen B0"):
                verify_native(root, "r1")

    def test_nonfinite_and_truncated_geometry_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "bad.str"
            for invalid in (STR.replace("100", "NaN"), STR.replace("0,0,0,0,END", "")):
                target.write_text(invalid)
                with self.assertRaises(ValueError):
                    read_string(target)

    def test_traversal_ids_are_rejected(self):
        for candidate in ("../outside", "a/b", "C:\\secret", "", "x;command"):
            with self.assertRaises(ValueError):
                identifier(candidate)

    def test_censored_missing_and_real_zero_remain_distinct(self):
        self.assertEqual(assay_value("<0.02"), ("below_detection", 0.02))
        self.assertEqual(assay_value("N/A"), ("missing", None))
        self.assertEqual(assay_value("0"), ("numeric", 0.0))
        for invalid in ("NaN", "-1", "<0", "bad"):
            with self.assertRaises(ValueError):
                assay_value(invalid)

    def test_depth_orphans_and_duplicates_preserve_source(self):
        tables = {"collar": [{"hole_id": "H1", "x": "1", "y": "2", "z": "3", "max_depth": "10"}],
                  "survey": [{"hole_id": "H1", "depth": "8", "dip": "-60", "azimuth": "90"},
                             {"hole_id": "H1", "depth": "2", "dip": "-60", "azimuth": "90"}],
                  "lithology": [], "assay": [{"hole_id": "MISSING", "sample_id": "S1", "from": "4", "to": "2", "au_raw": "<0.02"}]}
        before = copy.deepcopy(tables)
        result = validate(tables)
        self.assertEqual(tables, before)
        self.assertEqual(result["status"], "FAIL")
        self.assertTrue({"SURVEY_ORDER", "ORPHAN_HOLE", "INTERVAL_ORDER"}.issubset(result["issues_by_rule"]))
        self.assertFalse(result["estimation_ready"])

    def test_owned_process_probe(self):
        self.assertTrue(process_alive(os.getpid()))

    def test_stale_plan_never_launches_a_process(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_run(root)
            executable = root / "test-only.exe"
            executable.write_bytes(b"UNIT_TEST_FIXTURE_NOT_EXECUTABLE")
            template = root / native.TEMPLATE
            template.parent.mkdir(parents=True)
            template.write_text("# UNIT TEST TEMPLATE")
            with patch.object(native, "SURPAC_EXE", executable), patch.object(native, "launch_surpac") as spawn:
                native.plan_native(root, "newrun")
                template.write_text("# CHANGED")
                with self.assertRaisesRegex(ValueError, "Stale plan"):
                    native.submit_job(root, "newrun")
                spawn.assert_not_called()

    def test_completed_job_cannot_hide_changed_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            run = self.make_run(root)
            verify_native(root, "r1")
            (run / "job.json").write_text(json.dumps({"state": "SUCCEEDED", "checks": "checks/independent.json"}))
            (run / "output.str").write_text(STR.replace("100", "101"))
            self.assertEqual(native.get_job(root, "r1")["state"], "FAILED")

    def test_known_launch_failure_releases_only_owned_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_run(root)
            executable = root / "test-only.exe"
            executable.write_bytes(b"UNIT_TEST_FIXTURE_NOT_EXECUTABLE")
            template = root / native.TEMPLATE
            template.parent.mkdir(parents=True)
            template.write_text("# UNIT TEST TEMPLATE")
            with patch.object(native, "SURPAC_EXE", executable), patch.object(native, "launch_surpac", side_effect=OSError("test launch denied")):
                native.plan_native(root, "launchfailure")
                job = native.submit_job(root, "launchfailure")
            self.assertEqual(job["state"], "FAILED")
            self.assertFalse((root / "runs/.native.lock").exists())

    def test_uncertain_launch_is_never_replayed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            run = self.make_run(root)
            executable = root / "test-only.exe"
            executable.write_bytes(b"UNIT_TEST_FIXTURE_NOT_EXECUTABLE")
            template = root / native.TEMPLATE
            template.parent.mkdir(parents=True)
            template.write_text("# UNIT TEST TEMPLATE")
            with patch.object(native, "SURPAC_EXE", executable), patch.object(native, "launch_surpac") as spawn:
                envelope = native.plan_native(root, "uncertain")
                uncertain = root / "runs/uncertain"
                uncertain.mkdir()
                (uncertain / "job.json").write_text(json.dumps({"state": "LAUNCHING", "plan_sha256": envelope["plan_sha256"]}))
                self.assertEqual(native.submit_job(root, "uncertain")["state"], "UNKNOWN_REQUIRES_RECONCILIATION")
                spawn.assert_not_called()


if __name__ == "__main__":
    unittest.main()
