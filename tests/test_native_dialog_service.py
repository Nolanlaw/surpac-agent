"""Unit tests for NativeDialogService, multi-channel lease coordination and MCP tools."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
import tempfile
import unittest

_tmp = Path(__file__).resolve().parents[1] / ".tmp_test"
_tmp.mkdir(exist_ok=True)
tempfile.tempdir = str(_tmp)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from surpac_bridge.native_dialogs import WC_DIALOG, DialogBackend, dialog_digest
from surpac_bridge.native_dialog_service import NativeDialogService
from surpac_bridge.native_lock import acquire_native_lock
import native_dialog_mcp


class MockBackend(DialogBackend):
    def __init__(self, pid: int = 5555):
        super().__init__(pid=pid)
        self.windows: list[dict] = []
        self.controls_map: dict[int, list[dict]] = {}
        self.calls: list[dict] = []
        self.fail_hook = None

    def get_desktop_windows(self) -> list[dict]:
        return [dict(w) for w in self.windows]

    def get_child_controls(self, dialog_hwnd: int, limit: int = 50) -> list[dict]:
        controls = self.controls_map.get(dialog_hwnd, [])
        return [dict(c) for c in controls[:limit]]

    def send_button_action(
        self,
        dialog_hwnd: int,
        button_hwnd: int,
        control_id: int,
        method: str = "BM_CLICK",
        timeout_ms: int = 3000,
    ) -> dict:
        record = {
            "dialog_hwnd": dialog_hwnd,
            "button_hwnd": button_hwnd,
            "control_id": control_id,
            "method": method,
            "timeout_ms": timeout_ms,
        }
        self.calls.append(record)
        if self.fail_hook:
            return self.fail_hook(record)
        return {
            "ok": True,
            "method": method,
            "control_id": control_id,
            "button_hwnd": button_hwnd,
            "dialog_hwnd": dialog_hwnd,
            "result_code": 0,
        }


class FakeFastMCP:
    """Minimal FastMCP harness for testing tool registrations."""
    def __init__(self):
        self.tools = {}

    def tool(self, name=None, annotations=None):
        def decorator(fn):
            tool_name = name or fn.__name__
            self.tools[tool_name] = {
                "func": fn,
                "annotations": annotations,
            }
            return fn
        return decorator


class NativeDialogServiceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.session_id = "session-expert-001"
        self.pid = 5555
        self.current_time = 1000.0

        # Setup session directory structure required by _binding
        self.session_dir = self.root / "runs/surpac-session" / self.session_id
        self.session_dir.mkdir(parents=True, exist_ok=True)
        self.app_dir = self.session_dir / "work"
        self.app_dir.mkdir(parents=True, exist_ok=True)

        self.binding_data = {
            "session_id": self.session_id,
            "cwd": str(self.app_dir),
            "identity": {
                "pid": self.pid,
                "start_time": 1234567.0,
                "executable": "C:/Surpac/surpac2.exe",
            },
        }
        (self.session_dir / "binding.json").write_text(
            json.dumps(self.binding_data), encoding="utf8"
        )

        self.launch_data = {
            "owned": True,
            "pid": self.pid,
            "execution_desktop": "SurpacNative_testdesktop",
        }
        (self.app_dir / "owned_launch.json").write_text(
            json.dumps(self.launch_data), encoding="utf8"
        )

        # Setup mock backend with a modal dialog
        self.backend = MockBackend(pid=self.pid)
        self.main_hwnd = 100
        self.dialog_hwnd = 200
        self.button_hwnd = 201

        self.backend.windows = [
            {
                "hwnd": self.main_hwnd,
                "pid": self.pid,
                "title": "GEOVIA Surpac",
                "class_name": "SunAwtFrame",
                "enabled": False,
                "visible": True,
                "style": 0x14CF0000 | 0x08000000,
                "ex_style": 0,
                "rect": [0, 0, 1920, 1080],
            },
            {
                "hwnd": self.dialog_hwnd,
                "pid": self.pid,
                "title": "Warning Modal",
                "class_name": WC_DIALOG,
                "enabled": True,
                "visible": True,
                "style": 0x94C800C4,
                "ex_style": 0,
                "rect": [400, 300, 800, 600],
            },
        ]

        self.controls = [
            {
                "hwnd": self.button_hwnd,
                "control_id": 1,
                "standard_id_name": "IDOK",
                "class_name": "Button",
                "type": "button",
                "button_type": "def_push_button",
                "is_default": True,
                "text": "OK",
                "is_password": False,
                "enabled": True,
                "visible": True,
                "style": 0x50010001,
                "ex_style": 0,
                "rect": [500, 500, 600, 530],
            },
            {
                "hwnd": 202,
                "control_id": 2,
                "standard_id_name": "IDCANCEL",
                "class_name": "Button",
                "type": "button",
                "button_type": "push_button",
                "is_default": False,
                "text": "Cancel",
                "is_password": False,
                "enabled": True,
                "visible": True,
                "style": 0x50010000,
                "ex_style": 0,
                "rect": [620, 500, 720, 530],
            },
        ]
        self.backend.controls_map[self.dialog_hwnd] = self.controls

        self.service = NativeDialogService(
            root=self.root,
            clock=lambda: self.current_time,
            backend=self.backend,
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_lease_coordination_dedicated_begin_and_end(self):
        # Calling observe before begin should fail because no lease exists
        with self.assertRaises(ValueError) as err:
            self.service.observe(self.session_id)
        self.assertIn("No active GUI/control lease", str(err.exception))

        # Call begin to acquire dedicated lease
        res = self.service.begin(self.session_id)
        self.assertEqual(res["state"], "ACTIVE")
        self.assertFalse(res["reused"])
        self.assertEqual(res["channel"], "native-dialogs")
        self.assertTrue((self.root / "runs/.native.lock").exists())

        # Observe now works
        obs = self.service.observe(self.session_id)
        self.assertIsNotNone(obs["observation_id"])

        # End dedicated lease releases .native.lock
        end_res = self.service.end(self.session_id, obs["observation_id"])
        self.assertEqual(end_res["state"], "ENDED")
        self.assertFalse((self.root / "runs/.native.lock").exists())

    def test_lease_coordination_reuses_active_scl_function_native_lock(self):
        # Simulate an active SclFunction currently awaiting a modal dialog
        scl_owner = {
            "run_id": "scl-native-func-001",
            "session_id": self.session_id,
            "token": "secret-scl-token",
        }
        acquire_native_lock(self.root, scl_owner)
        self.assertTrue((self.root / "runs/.native.lock").exists())

        # Service.begin detects existing native lock for this session
        begin_res = self.service.begin(self.session_id)
        self.assertEqual(begin_res["state"], "ACTIVE")
        self.assertTrue(begin_res["reused"])
        self.assertEqual(begin_res["channel"], "native-lock")

        # Observe and act work directly under the shared lock
        obs = self.service.observe(self.session_id)
        act_res = self.service.act(
            session_id=self.session_id,
            observation_id=obs["observation_id"],
            control_id=1,
            command_id="cmd-dismiss-001",
        )
        self.assertEqual(act_res["state"], "SUCCEEDED")

        # Ending dialog lease must NOT release the SclFunction's lock!
        end_res = self.service.end(self.session_id)
        self.assertEqual(end_res["state"], "ENDED")
        self.assertTrue((self.root / "runs/.native.lock").exists())
        lock_content = json.loads((self.root / "runs/.native.lock").read_text(encoding="utf8"))
        self.assertEqual(lock_content["run_id"], "scl-native-func-001")

    def test_lease_coordination_reuses_java_controls_lease(self):
        # Simulate java-controls active lease
        java_dir = self.root / "runs/java-controls" / self.session_id
        java_dir.mkdir(parents=True, exist_ok=True)
        (java_dir / "lease.json").write_text(
            json.dumps({"run_id": "java-run-1", "state": "ACTIVE"}), encoding="utf8"
        )
        acquire_native_lock(
            self.root,
            {"run_id": "java-run-1", "session_id": self.session_id, "token": "tok"},
        )

        begin_res = self.service.begin(self.session_id)
        self.assertEqual(begin_res["state"], "ACTIVE")
        self.assertTrue(begin_res["reused"])
        self.assertEqual(begin_res["channel"], "java-controls")

    def test_rejects_non_private_input_desktop(self):
        # If execution desktop is user desktop (Default), reject native control
        self.launch_data["execution_desktop"] = "Default"
        (self.app_dir / "owned_launch.json").write_text(
            json.dumps(self.launch_data), encoding="utf8"
        )
        self.service.begin(self.session_id)
        with self.assertRaises(ValueError) as err:
            self.service.observe(self.session_id)
        self.assertIn("owned private-desktop copy", str(err.exception))

    def test_observe_and_act_end_to_end_workflow(self):
        self.service.begin(self.session_id)

        # 1. Observe modal dialog
        obs = self.service.observe(self.session_id)
        obs_id = obs["observation_id"]
        self.assertTrue(obs["main_window_disabled"])
        self.assertEqual(obs["dialog"]["hwnd"], self.dialog_hwnd)
        self.assertEqual(len(obs["buttons"]), 2)
        self.assertIsNotNone(obs["layout_digest"])

        # Verify observation artifact was saved
        obs_file = (
            self.root / "runs/native-dialogs" / self.session_id / "observations" / f"{obs_id}.json"
        )
        self.assertTrue(obs_file.is_file())
        saved_obs = json.loads(obs_file.read_text(encoding="utf8"))
        self.assertFalse(saved_obs["consumed"])

        # 2. Act on OK button (IDOK=1)
        act_res = self.service.act(
            session_id=self.session_id,
            observation_id=obs_id,
            control_id=1,
            command_id="cmd-act-001",
            method="BM_CLICK",
        )
        self.assertEqual(act_res["state"], "SUCCEEDED")
        self.assertEqual(act_res["command_id"], "cmd-act-001")
        self.assertEqual(act_res["control"]["control_id"], 1)
        self.assertEqual(act_res["control"]["standard_id_name"], "IDOK")
        self.assertFalse(act_res.get("replayed", False))

        # Verify observation was marked consumed
        saved_obs_after = json.loads(obs_file.read_text(encoding="utf8"))
        self.assertTrue(saved_obs_after["consumed"])

        # 3. Read back action using get_action
        action_record = self.service.get_action(self.session_id, "cmd-act-001")
        self.assertEqual(action_record["state"], "SUCCEEDED")
        self.assertEqual(action_record["command_id"], "cmd-act-001")

    def test_one_use_observation_rejects_second_act(self):
        self.service.begin(self.session_id)
        obs = self.service.observe(self.session_id)
        obs_id = obs["observation_id"]

        # First act consumes observation
        self.service.act(
            session_id=self.session_id,
            observation_id=obs_id,
            control_id=1,
            command_id="cmd-first",
        )

        # Second act with same observation must be rejected
        with self.assertRaises(ValueError) as err:
            self.service.act(
                session_id=self.session_id,
                observation_id=obs_id,
                control_id=2,
                command_id="cmd-second",
            )
        self.assertIn("consumed or expired", str(err.exception))

    def test_idempotent_command_replay_and_conflict_rejection(self):
        self.service.begin(self.session_id)
        obs = self.service.observe(self.session_id)
        obs_id = obs["observation_id"]

        # Act with cmd-repeat
        res1 = self.service.act(
            session_id=self.session_id,
            observation_id=obs_id,
            control_id=1,
            command_id="cmd-repeat",
        )
        self.assertEqual(res1["state"], "SUCCEEDED")
        self.assertFalse(res1.get("replayed", False))
        self.assertEqual(len(self.backend.calls), 1)

        # Calling act again with identical command_id and same intent returns replayed receipt
        res2 = self.service.act(
            session_id=self.session_id,
            observation_id=obs_id,
            control_id=1,
            command_id="cmd-repeat",
        )
        self.assertEqual(res2["state"], "SUCCEEDED")
        self.assertTrue(res2.get("replayed", False))
        # Must NOT have made another native call
        self.assertEqual(len(self.backend.calls), 1)

        # Calling act with same command_id but DIFFERENT control_id must be rejected
        with self.assertRaises(ValueError) as err:
            self.service.act(
                session_id=self.session_id,
                observation_id=obs_id,
                control_id=2,  # different control
                command_id="cmd-repeat",
            )
        self.assertIn("conflicting intent rejected", str(err.exception))

    def test_timeout_persists_unknown_state_without_retry(self):
        def timeout_hook(record):
            raise TimeoutError("Simulated SendMessageTimeoutW expiration")

        self.backend.fail_hook = timeout_hook
        self.service.begin(self.session_id)
        obs = self.service.observe(self.session_id)

        res = self.service.act(
            session_id=self.session_id,
            observation_id=obs["observation_id"],
            control_id=1,
            command_id="cmd-timeout",
        )
        self.assertEqual(res["state"], "UNKNOWN")
        self.assertIn("Do not resend", res["next_action"])

        # Re-querying the same command returns the cached UNKNOWN state
        cached = self.service.get_action(self.session_id, "cmd-timeout")
        self.assertEqual(cached["state"], "UNKNOWN")

    def test_concurrent_operation_lock_prevents_overlap(self):
        self.service.begin(self.session_id)
        lock_file = (
            self.root / "runs/native-dialogs" / self.session_id / ".operation.lock"
        )
        lock_file.write_text("9999", encoding="utf8")

        with self.assertRaises(ValueError) as err:
            self.service.observe(self.session_id)
        self.assertIn("CONTROL_CHANNEL_BUSY", str(err.exception))

    def test_fastmcp_registration_and_schemas(self):
        fake_mcp = FakeFastMCP()
        registered_service = native_dialog_mcp.register(
            fake_mcp, root=self.root, service=self.service
        )
        self.assertIs(registered_service, self.service)

        expected_tools = {
            "surpac_native_dialog_begin",
            "surpac_native_dialog_observe",
            "surpac_native_dialog_act",
            "surpac_native_dialog_get_action",
            "surpac_native_dialog_end",
        }
        self.assertEqual(set(fake_mcp.tools.keys()), expected_tools)

        # Verify hints
        observation_annotations = fake_mcp.tools["surpac_native_dialog_observe"]["annotations"]
        self.assertFalse(observation_annotations.readOnlyHint)
        self.assertFalse(observation_annotations.idempotentHint)
        self.assertTrue(fake_mcp.tools["surpac_native_dialog_get_action"]["annotations"].readOnlyHint)
        self.assertFalse(fake_mcp.tools["surpac_native_dialog_act"]["annotations"].readOnlyHint)

        # Async call tool functions
        async def run_tools():
            begin_fn = fake_mcp.tools["surpac_native_dialog_begin"]["func"]
            params = native_dialog_mcp.SessionInput(session_id=self.session_id)
            res_begin = await begin_fn(params)
            self.assertEqual(res_begin["state"], "ACTIVE")

            observe_fn = fake_mcp.tools["surpac_native_dialog_observe"]["func"]
            obs_params = native_dialog_mcp.DialogObserveInput(
                session_id=self.session_id, limit=10
            )
            res_obs = await observe_fn(obs_params)
            self.assertIsNotNone(res_obs["observation_id"])

            act_fn = fake_mcp.tools["surpac_native_dialog_act"]["func"]
            act_params = native_dialog_mcp.DialogActInput(
                session_id=self.session_id,
                observation_id=res_obs["observation_id"],
                control_id=1,
                command_id="cmd-mcp-01",
                method="BM_CLICK",
            )
            res_act = await act_fn(act_params)
            self.assertEqual(res_act["state"], "SUCCEEDED")

            get_fn = fake_mcp.tools["surpac_native_dialog_get_action"]["func"]
            get_params = native_dialog_mcp.DialogGetActionInput(
                session_id=self.session_id, command_id="cmd-mcp-01"
            )
            res_get = await get_fn(get_params)
            self.assertEqual(res_get["state"], "SUCCEEDED")

            end_fn = fake_mcp.tools["surpac_native_dialog_end"]["func"]
            end_params = native_dialog_mcp.DialogEndInput(session_id=self.session_id)
            res_end = await end_fn(end_params)
            self.assertEqual(res_end["state"], "ENDED")

        asyncio.run(run_tools())


    def test_worker_script_path_validation(self):
        import subprocess
        from surpac_bridge.runtime import scientific_python
        worker_script = Path(__file__).resolve().parents[1] / "tools/native_dialog_worker.py"
        py = scientific_python(Path(__file__).resolve().parents[1])

        # Test 1: Worker rejects file outside runs
        outside_file = self.root / "outside.request.json"
        outside_file.write_text("{}", encoding="utf8")
        proc = subprocess.run(
            [str(py), "-X", "utf8", "-B", str(worker_script), str(outside_file)],
            capture_output=True,
            text=True,
            encoding="utf8",
            errors="replace",
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("escapes task state directory", proc.stderr)

        # Test 2: Worker rejects missing argument
        proc_no_arg = subprocess.run(
            [str(py), "-X", "utf8", "-B", str(worker_script)],
            capture_output=True,
            text=True,
            encoding="utf8",
            errors="replace",
        )
        self.assertNotEqual(proc_no_arg.returncode, 0)
        self.assertIn("Specify one internally generated request file", proc_no_arg.stderr)

if __name__ == "__main__":
    unittest.main()
