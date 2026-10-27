"""Shared writer ownership must remain compatible with historical jobs."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from surpac_bridge.native_lock import acquire_native_lock, release_native_lock


class NativeLockTests(unittest.TestCase):
    def test_live_control_lease_explains_handoff_without_exposing_token_or_changing_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            acquire_native_lock(root,dict(run_id='gui-owned',session_id='sp-owned',token='private-fence'))
            original=(root/'runs/.native.lock').read_bytes()
            with self.assertRaises(FileExistsError) as caught:
                acquire_native_lock(root,dict(run_id='native-read'))
            message=str(caught.exception)
            self.assertIn('observation_id',message)
            self.assertIn('surpac_controls_end',message)
            self.assertNotIn('private-fence',message)
            self.assertEqual((root/'runs/.native.lock').read_bytes(),original)
    def test_old_and_session_writers_exclude_each_other(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            acquire_native_lock(root, {"run_id": "old-job", "plan_sha256": "a"})
            with self.assertRaises(FileExistsError):
                acquire_native_lock(root, {"run_id": "session-command", "token": "one"})
            self.assertFalse(release_native_lock(root, "other"))
            self.assertTrue(release_native_lock(root, "old-job"))
            acquire_native_lock(root, {"run_id": "session-command", "token": "one"})
            self.assertFalse(release_native_lock(root, "session-command", "two"))
            self.assertTrue(release_native_lock(root, "session-command", "one"))

    def test_corrupt_lock_is_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "runs").mkdir()
            path = root / "runs/.native.lock"
            path.write_text("interrupted", encoding="utf8")
            with self.assertRaises(ValueError):
                release_native_lock(root, "any")
            self.assertEqual(path.read_text(), "interrupted")


if __name__ == "__main__":
    unittest.main()
