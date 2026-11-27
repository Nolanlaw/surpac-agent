"""Native output discovery must not silently drop an unfamiliar file format."""
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tools")]
from surpac_bridge.native_functions import NativeFunctionService


class NativeOutputInventoryTests(unittest.TestCase):
    def test_unknown_engineering_formats_are_reported_and_hashed(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cwd = root / "runs/copy"
            cwd.mkdir(parents=True)
            service = NativeFunctionService(root, None)
            for name in ("experimental.evg", "model.vgm", "newformat.vendor_export"):
                (cwd / name).write_bytes(b"saved by native solver")
            found = service._files(cwd)
            self.assertEqual(set(found), {"experimental.evg", "model.vgm", "newformat.vendor_export"})
            self.assertEqual(found["experimental.evg"]["sha256"], hashlib.sha256(b"saved by native solver").hexdigest())

    def test_runtime_management_files_and_nested_directories_do_not_create_export_noise(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cwd = root / "runs/copy"
            cwd.mkdir(parents=True)
            for name in ("binding.json", "owned_launch.json", "bootstrap.tcl", "bootstrap.tsv",
                         "defaults-display.ssi", "stdout.log", "stderr.log"):
                (cwd / name).write_text("internal", encoding="ascii")
            (cwd / "nested").mkdir()
            (cwd / "nested/nested.evg").write_bytes(b"not in the stated top-level inventory")
            self.assertEqual(NativeFunctionService(root, None)._files(cwd), {})

    def test_created_modified_removed_unknown_formats_have_correct_change_receipts(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cwd = root / "runs/copy"
            cwd.mkdir(parents=True)
            (cwd / "modified.evg").write_bytes(b"old")
            (cwd / "removed.vendor_export").write_bytes(b"old")
            service = NativeFunctionService(root, None)
            record = dict(owned_cwd=str(cwd), before_files=service._files(cwd))
            (cwd / "modified.evg").write_bytes(b"new")
            (cwd / "removed.vendor_export").unlink()
            (cwd / "created.vgm").write_bytes(b"new")
            service._capture_files(record)
            changes = {Path(item["artifact"]).name: item["change"] for item in record["files_observed_since_open"]}
            self.assertEqual(changes, {"modified.evg": "modified", "removed.vendor_export": "removed", "created.vgm": "created"})

    def test_fast_same_size_small_file_overwrites_within_coarse_mtime_tick_are_always_detected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cwd = root / "runs/copy"
            cwd.mkdir(parents=True)
            target = cwd / "same_size.evg"
            service = NativeFunctionService(root, None)
            for idx in range(50):
                target.write_bytes(f"A{idx:04d}".encode("ascii"))
                record = dict(owned_cwd=str(cwd), before_files=service._files(cwd))
                target.write_bytes(f"B{idx:04d}".encode("ascii"))
                service._capture_files(record)
                changes = {Path(item["artifact"]).name: item["change"] for item in record["files_observed_since_open"]}
                self.assertEqual(changes, {"same_size.evg": "modified"}, f"Missed same-tick overwrite at iter {idx}")


if __name__ == "__main__":
    unittest.main()
