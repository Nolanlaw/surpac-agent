"""Isolated unit tests for native lease owner recovery in JavaControlService."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch, MagicMock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from surpac_bridge.java_control_service import JavaControlService


class NativeLeaseOwnerRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.runs = self.root / "runs"
        self.runs.mkdir(parents=True, exist_ok=True)
        self.service = JavaControlService(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def test_ordinary_command_with_old_ended_gui_lease_advertises_owner_and_no_exception(self):
        """When .native.lock is held by an ordinary command and old ended lease.json exists,
        _recover_ended_lease must not call _lease, must not raise, advertises owner, and leaves files unchanged."""
        sid = "sp-sess1"
        cid = "cmd-edit-01"
        rid = "sc-abc12345"
        owner = {"run_id": rid, "token": "sig-999", "session_id": sid, "command_id": cid}
        lock_path = self.runs / ".native.lock"
        lock_path.write_text(json.dumps(owner), encoding="utf8")
        lock_bytes_before = lock_path.read_bytes()

        # Old ended GUI lease in java-controls
        gui_dir = self.runs / "java-controls" / sid
        gui_dir.mkdir(parents=True, exist_ok=True)
        lease_path = gui_dir / "lease.json"
        lease_data = {"run_id": "gui-old-01", "token": "tok-old", "session_id": sid, "state": "ENDED"}
        lease_path.write_text(json.dumps(lease_data), encoding="utf8")
        lease_bytes_before = lease_path.read_bytes()

        # Editing command record exists
        cmd_dir = self.runs / "surpac-session" / sid / cid
        cmd_dir.mkdir(parents=True, exist_ok=True)
        (cmd_dir / "command.json").write_text(json.dumps({"command_id": cid, "state": "RUNNING"}), encoding="utf8")

        result = self.service._recover_ended_lease()

        self.assertIsInstance(result, dict)
        self.assertEqual(result["state"], "NATIVE_LEASE_HELD")
        self.assertEqual(result["session_id"], sid)
        self.assertEqual(result["run_id"], rid)
        self.assertEqual(result["command_id"], cid)
        self.assertEqual(result["owner"], owner)
        self.assertEqual(result["reconciliation_hint"], "surpac_get_command")
        self.assertFalse(result["execution_performed"])
        self.assertIn("surpac_get_command", result["next_action"])

        # Neither lock nor lease file was mutated
        self.assertEqual(lock_path.read_bytes(), lock_bytes_before)
        self.assertEqual(lease_path.read_bytes(), lease_bytes_before)

    def test_ordinary_command_with_old_active_mismatched_gui_lease_does_not_call_lease(self):
        """Even if old lease.json has state ACTIVE with a different run_id, non-gui lock must not call _lease."""
        sid = "sp-sess1"
        cid = "cmd-edit-02"
        rid = "sc-xyz789"
        owner = {"run_id": rid, "token": "sig-888", "session_id": sid, "command_id": cid}
        lock_path = self.runs / ".native.lock"
        lock_path.write_text(json.dumps(owner), encoding="utf8")

        gui_dir = self.runs / "java-controls" / sid
        gui_dir.mkdir(parents=True, exist_ok=True)
        lease_path = gui_dir / "lease.json"
        lease_data = {"run_id": "gui-stale", "token": "tok-stale", "session_id": sid, "state": "ACTIVE"}
        lease_path.write_text(json.dumps(lease_data), encoding="utf8")

        with patch.object(self.service, "_lease") as mock_lease:
            result = self.service._recover_ended_lease()
            mock_lease.assert_not_called()

        self.assertEqual(result["state"], "NATIVE_LEASE_HELD")
        self.assertEqual(result["owner"], owner)
        self.assertEqual(result["command_id"], cid)

    def test_native_function_lock_with_known_record_hints_surpac_function_get(self):
        """When record exists in java-controls/.../functions/.../command.json, hint is surpac_function_get."""
        sid = "sp-sess2"
        cid = "fn-stope-01"
        rid = "sc-func100"
        owner = {"run_id": rid, "token": "tok-fn", "session_id": sid, "command_id": cid}
        lock_path = self.runs / ".native.lock"
        lock_path.write_text(json.dumps(owner), encoding="utf8")

        func_dir = self.runs / "java-controls" / sid / "functions" / cid
        func_dir.mkdir(parents=True, exist_ok=True)
        (func_dir / "command.json").write_text(json.dumps({"command_id": cid, "state": "RUNNING"}), encoding="utf8")

        result = self.service._recover_ended_lease()

        self.assertEqual(result["state"], "NATIVE_LEASE_HELD")
        self.assertEqual(result["session_id"], sid)
        self.assertEqual(result["command_id"], cid)
        self.assertEqual(result["owner"], owner)
        self.assertEqual(result["reconciliation_hint"], "surpac_function_get")
        self.assertIn("surpac_function_get", result["next_action"])

    def test_ordinary_command_without_disk_record_has_no_invented_distinction(self):
        """When no command.json exists on disk, no reconciliation_hint is invented."""
        sid = "sp-sess3"
        cid = "cmd-unrecorded"
        rid = "sc-orphan"
        owner = {"run_id": rid, "token": "tok-orphan", "session_id": sid, "command_id": cid}
        lock_path = self.runs / ".native.lock"
        lock_path.write_text(json.dumps(owner), encoding="utf8")

        result = self.service._recover_ended_lease()

        self.assertEqual(result["state"], "NATIVE_LEASE_HELD")
        self.assertEqual(result["session_id"], sid)
        self.assertEqual(result["command_id"], cid)
        self.assertEqual(result["owner"], owner)
        self.assertNotIn("reconciliation_hint", result)
        self.assertIn("Reconcile this existing native run/session using its advertised tools", result["next_action"])

    def test_unknown_corrupted_or_malformed_lock_retained_without_mutation(self):
        """Corrupted or non-dict lock content is preserved and returns NATIVE_LEASE_HELD."""
        lock_path = self.runs / ".native.lock"

        # Corrupted JSON
        lock_path.write_text("{corrupt: json}", encoding="utf8")
        result = self.service._recover_ended_lease()
        self.assertEqual(result["state"], "NATIVE_LEASE_HELD")
        self.assertEqual(lock_path.read_text(encoding="utf8"), "{corrupt: json}")

        # Non-dict JSON
        lock_path.write_text(json.dumps(["not", "a", "dict"]), encoding="utf8")
        result = self.service._recover_ended_lease()
        self.assertEqual(result["state"], "NATIVE_LEASE_HELD")
        self.assertEqual(lock_path.read_text(encoding="utf8"), json.dumps(["not", "a", "dict"]))

        # Arbitrary custom owner without session_id
        custom_owner = {"run_id": "batch-job-42", "note": "external script"}
        lock_path.write_text(json.dumps(custom_owner), encoding="utf8")
        result = self.service._recover_ended_lease()
        self.assertEqual(result["state"], "NATIVE_LEASE_HELD")
        self.assertEqual(result["owner"], custom_owner)
        self.assertEqual(result["run_id"], "batch-job-42")
        self.assertIsNone(result["session_id"])
        self.assertEqual(lock_path.read_text(encoding="utf8"), json.dumps(custom_owner))

    def test_exited_legacy_readonly_lock_reclaimed(self):
        """Safe legacy readonly recovery returns None when _reclaim_exited_read succeeds."""
        reader = {"run_id": "sr-" + "a" * 32, "token": "sr-" + "a" * 32, "session_id": "sp-" + "b" * 24}
        lock_path = self.runs / ".native.lock"
        lock_path.write_text(json.dumps(reader), encoding="utf8")

        with patch("surpac_bridge.native_lock._reclaim_exited_read", return_value=True) as mock_reclaim:
            result = self.service._recover_ended_lease()
            mock_reclaim.assert_called_once_with(self.root, lock_path, reader)
            self.assertIsNone(result)

    def test_gui_matching_ended_recovery_preserved(self):
        """When GUI session lock matches lease and process ended, end(sid) is called and returns None."""
        sid = "sp-gui-ended"
        rid = "gui-session-01"
        tok = "tok-gui-01"
        owner = {"run_id": rid, "token": tok, "session_id": sid}
        lock_path = self.runs / ".native.lock"
        lock_path.write_text(json.dumps(owner), encoding="utf8")

        gui_dir = self.runs / "java-controls" / sid
        gui_dir.mkdir(parents=True, exist_ok=True)
        lease_path = gui_dir / "lease.json"
        lease_path.write_text(json.dumps({"run_id": rid, "token": tok, "session_id": sid, "state": "ACTIVE"}), encoding="utf8")

        with patch.object(self.service, "_lease", return_value={"session_id": sid, "run_id": rid, "token": tok, "state": "ACTIVE"}):
            with patch.object(self.service, "end", return_value={"state": "ENDED"}) as mock_end:
                result = self.service._recover_ended_lease()
                mock_end.assert_called_once_with(sid)
                self.assertIsNone(result)

    def test_live_gui_session_retained_with_reason(self):
        """When GUI session is live, end(sid) raises ValueError which is caught and returned with reason."""
        sid = "sp-gui-live"
        rid = "gui-session-02"
        tok = "tok-gui-02"
        owner = {"run_id": rid, "token": tok, "session_id": sid}
        lock_path = self.runs / ".native.lock"
        lock_path.write_text(json.dumps(owner), encoding="utf8")
        lock_bytes_before = lock_path.read_bytes()

        gui_dir = self.runs / "java-controls" / sid
        gui_dir.mkdir(parents=True, exist_ok=True)
        lease_path = gui_dir / "lease.json"
        lease_path.write_text(json.dumps({"run_id": rid, "token": tok, "session_id": sid, "state": "ACTIVE"}), encoding="utf8")

        with patch.object(self.service, "_lease", return_value={"session_id": sid, "run_id": rid, "token": tok, "state": "ACTIVE"}):
            with patch.object(self.service, "end", side_effect=ValueError("Process is still running")):
                result = self.service._recover_ended_lease()

        self.assertEqual(result["state"], "NATIVE_LEASE_HELD")
        self.assertEqual(result["session_id"], sid)
        self.assertEqual(result["run_id"], rid)
        self.assertEqual(result["reason"], "Process is still running")
        self.assertEqual(lock_path.read_bytes(), lock_bytes_before)

    def test_open_copy_returns_native_lease_held_without_launching(self):
        """open_copy must return NATIVE_LEASE_HELD directly when an ordinary command holds lock."""
        sid = "sp-sess-copy"
        cid = "cmd-edit-copy"
        rid = "sc-copy123"
        owner = {"run_id": rid, "token": "tok-c", "session_id": sid, "command_id": cid}
        (self.runs / ".native.lock").write_text(json.dumps(owner), encoding="utf8")

        # Old ended lease
        gui_dir = self.runs / "java-controls" / sid
        gui_dir.mkdir(parents=True, exist_ok=True)
        (gui_dir / "lease.json").write_text(json.dumps({"run_id": "gui-old", "token": "tok-o", "session_id": sid, "state": "ENDED"}), encoding="utf8")

        # Known command record
        cmd_dir = self.runs / "surpac-session" / sid / cid
        cmd_dir.mkdir(parents=True, exist_ok=True)
        (cmd_dir / "command.json").write_text(json.dumps({"command_id": cid}), encoding="utf8")

        mock_opener = MagicMock()
        self.service.native_opener = mock_opener

        result = self.service.open_copy("run-001", "mesh.dtm")

        self.assertEqual(result["state"], "NATIVE_LEASE_HELD")
        self.assertEqual(result["reconciliation_hint"], "surpac_get_command")
        self.assertEqual(result["command_id"], cid)
        self.assertEqual(result["owner"], owner)
        mock_opener.assert_not_called()


if __name__ == "__main__":
    unittest.main()
