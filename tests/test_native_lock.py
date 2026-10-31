"""Shared writer ownership must remain compatible with historical jobs."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from surpac_bridge.native_lock import acquire_native_lock, release_native_lock


class NativeLockTests(unittest.TestCase):
    @unittest.skipUnless(os.name == 'nt', 'Windows native process identity')
    def test_exited_owned_read_recovers_and_preserves_its_exact_record(self):
        from surpac_bridge.session import _process_identity
        child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
        try:
            identity = _process_identity(child.pid)
            self.assertIsNotNone(identity)
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                sid = 'sp-' + 'a' * 24
                directory = root / 'runs/surpac-session' / sid
                directory.mkdir(parents=True)
                (directory / 'binding.json').write_text(json.dumps(dict(session_id=sid, owned=True,
                    cwd=str(root / 'runs/copy'), identity=dict(pid=child.pid, start_time=identity[1]))), encoding='utf8')
                reader = dict(run_id='sr-' + 'b' * 32, token='sr-' + 'b' * 32, session_id=sid)
                acquire_native_lock(root, reader)
                original = (root / 'runs/.native.lock').read_bytes()
                with self.assertRaises(FileExistsError):
                    acquire_native_lock(root, dict(run_id='next-task'))
                self.assertEqual((root / 'runs/.native.lock').read_bytes(), original)
                child.terminate()
                child.wait(timeout=10)
                acquire_native_lock(root, dict(run_id='next-task'))
                self.assertEqual(json.loads((root / 'runs/.native.lock').read_text())['run_id'], 'next-task')
                evidence = list((root / 'runs/native-read-recovery').glob('*.json'))
                self.assertEqual(len(evidence), 1)
                recovered = json.loads(evidence[0].read_text(encoding='utf8'))
                self.assertEqual(recovered['previous_owner'], reader)
                self.assertEqual(recovered['state'], 'EXITED_READ_RECLAIMED')
                self.assertTrue(release_native_lock(root, 'next-task'))
        finally:
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=10)

    def test_ambiguous_read_and_nonread_locks_are_preserved(self):
        for reader in (dict(run_id='sr-'+'a'*32, token='different', session_id='sp-'+'b'*24),
                       dict(run_id='sr-'+'a'*32, token='sr-'+'a'*32, session_id='sp-'+'b'*24),
                       dict(run_id='command', token='x', session_id='sp-'+'b'*24)):
            with self.subTest(reader=reader), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                acquire_native_lock(root, reader)
                original = (root / 'runs/.native.lock').read_bytes()
                with self.assertRaises(FileExistsError):
                    acquire_native_lock(root, dict(run_id='next-task'))
                self.assertEqual((root / 'runs/.native.lock').read_bytes(), original)

    @unittest.skipUnless(os.name == 'nt', 'Windows handle fencing')
    def test_uncertain_process_or_changed_record_does_not_reclaim(self):
        sid = 'sp-' + 'c' * 24
        reader = dict(run_id='sr-'+'d'*32, token='sr-'+'d'*32, session_id=sid)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            directory = root / 'runs/surpac-session' / sid
            directory.mkdir(parents=True)
            (directory / 'binding.json').write_text(json.dumps(dict(session_id=sid, owned=True,
                cwd=str(root / 'runs/copy'), identity=dict(pid=os.getpid(), start_time=1))), encoding='utf8')
            acquire_native_lock(root, reader)
            original = (root / 'runs/.native.lock').read_bytes()
            with patch('surpac_bridge.native_lock._exited_identity', return_value=None):
                with self.assertRaises(FileExistsError):
                    acquire_native_lock(root, dict(run_id='next-task'))
            self.assertEqual((root / 'runs/.native.lock').read_bytes(), original)
            def replacement_is_blocked(*_):
                with self.assertRaises(PermissionError):
                    (root / 'runs/.native.lock').unlink()
                return None
            with patch('surpac_bridge.native_lock._exited_identity', side_effect=replacement_is_blocked):
                with self.assertRaises(FileExistsError):
                    acquire_native_lock(root, dict(run_id='next-task'))
            self.assertEqual((root / 'runs/.native.lock').read_bytes(), original)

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
