"""Unit tests for native Win32 dialog observation and semantic button response."""
from __future__ import annotations

import hashlib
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

from surpac_bridge.native_dialogs import (
    WC_DIALOG,
    DialogBackend,
    button_type_info,
    dialog_digest,
    execute,
)


class MockDialogBackend(DialogBackend):
    def __init__(self, pid: int = 1234):
        super().__init__(pid=pid)
        self.windows: list[dict] = []
        self.controls_map: dict[int, list[dict]] = {}
        self.sent_actions: list[dict] = []
        self.action_hook = None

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
        action_record = {
            "dialog_hwnd": dialog_hwnd,
            "button_hwnd": button_hwnd,
            "control_id": control_id,
            "method": method,
            "timeout_ms": timeout_ms,
        }
        self.sent_actions.append(action_record)
        if self.action_hook:
            return self.action_hook(action_record)
        return {
            "ok": True,
            "method": method,
            "control_id": control_id,
            "button_hwnd": button_hwnd,
            "dialog_hwnd": dialog_hwnd,
            "result_code": 0,
        }


class NativeDialogsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.pid = 4321
        self.backend = MockDialogBackend(pid=self.pid)

        # Setup standard Surpac main window (disabled by modal)
        self.main_window = {
            "hwnd": 1000,
            "pid": self.pid,
            "title": "GEOVIA Surpac 2020",
            "class_name": "SunAwtFrame",
            "enabled": False,
            "visible": True,
            "style": 0x14CF0000 | 0x08000000,  # WS_DISABLED
            "ex_style": 0x00000100,
            "rect": [0, 0, 1920, 1080],
        }

        # Setup standard modal dialog (#32770)
        self.dialog_hwnd = 2000
        self.dialog_window = {
            "hwnd": self.dialog_hwnd,
            "pid": self.pid,
            "title": "Confirm Delete",
            "class_name": WC_DIALOG,
            "enabled": True,
            "visible": True,
            "style": 0x94C800C4,
            "ex_style": 0x00010101,
            "rect": [400, 300, 800, 500],
        }

        # Child controls: Static label, Edit password, OK button (IDOK=1), Cancel button (IDCANCEL=2)
        self.controls = [
            {
                "hwnd": 2001,
                "control_id": 65535,
                "standard_id_name": None,
                "class_name": "Static",
                "type": "static",
                "button_type": None,
                "is_default": False,
                "text": "Are you sure you want to delete this layer?",
                "is_password": False,
                "enabled": True,
                "visible": True,
                "style": 0x50000000,
                "ex_style": 0,
                "rect": [420, 330, 780, 360],
            },
            {
                "hwnd": 2002,
                "control_id": 101,
                "standard_id_name": None,
                "class_name": "Edit",
                "type": "edit",
                "button_type": None,
                "is_default": False,
                "text": None,
                "is_password": True,  # Password field text masked
                "enabled": True,
                "visible": True,
                "style": 0x50000020,  # ES_PASSWORD
                "ex_style": 0x00000200,
                "rect": [420, 370, 780, 400],
            },
            {
                "hwnd": 2003,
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
                "rect": [500, 430, 580, 460],
            },
            {
                "hwnd": 2004,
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
                "rect": [600, 430, 680, 460],
            },
        ]

        self.backend.windows = [self.main_window, self.dialog_window]
        self.backend.controls_map[self.dialog_hwnd] = self.controls

    def tearDown(self):
        self.tmp.cleanup()

    def test_observe_filters_to_owned_standard_dialogs(self):
        # Add an external dialog belonging to another PID
        other_pid_dialog = {
            "hwnd": 9999,
            "pid": 8888,
            "title": "External App Dialog",
            "class_name": WC_DIALOG,
            "enabled": True,
            "visible": True,
            "style": 0x94C800C4,
            "ex_style": 0,
            "rect": [100, 100, 300, 300],
        }
        self.backend.windows.append(other_pid_dialog)

        request = {"action": "observe", "session_id": "test-session", "limit": 50}
        result = execute(self.root, request, backend=self.backend)

        self.assertTrue(result["ok"])
        self.assertEqual(result["dialogs_count"], 1)
        self.assertEqual(result["dialog"]["hwnd"], self.dialog_hwnd)
        self.assertTrue(result["main_window_disabled"])
        self.assertEqual(result["main_window_hwnd"], 1000)
        self.assertIsNotNone(result["layout_digest"])

        # Ensure buttons are identified
        button_ids = [b["control_id"] for b in result["buttons"]]
        self.assertEqual(button_ids, [1, 2])

        # Password text must be omitted / None
        edits = [c for c in result["controls"] if c["type"] == "edit"]
        self.assertEqual(len(edits), 1)
        self.assertTrue(edits[0]["is_password"])
        self.assertIsNone(edits[0]["text"])

    def test_observe_respects_control_limit(self):
        request = {"action": "observe", "session_id": "test-session", "limit": 2}
        result = execute(self.root, request, backend=self.backend)
        self.assertTrue(result["ok"])
        self.assertEqual(len(result["controls"]), 2)

    def test_observe_handles_no_dialogs(self):
        self.backend.windows = [self.main_window]
        request = {"action": "observe", "session_id": "test-session"}
        result = execute(self.root, request, backend=self.backend)
        self.assertTrue(result["ok"])
        self.assertEqual(result["dialogs_count"], 0)
        self.assertIsNone(result["dialog"])
        self.assertEqual(result["controls"], [])
        self.assertEqual(result["buttons"], [])

    def test_observe_multiple_dialogs_prompts_dialog_id(self):
        second_dialog = {
            "hwnd": 3000,
            "pid": self.pid,
            "title": "Second Dialog",
            "class_name": WC_DIALOG,
            "enabled": True,
            "visible": True,
            "style": 0x94C800C4,
            "ex_style": 0,
            "rect": [200, 200, 500, 400],
        }
        self.backend.windows.append(second_dialog)

        request = {"action": "observe", "session_id": "test-session"}
        result = execute(self.root, request, backend=self.backend)
        self.assertTrue(result["ok"])
        self.assertEqual(result["dialogs_count"], 2)
        self.assertTrue(result.get("multiple_dialogs"))
        self.assertIsNone(result["dialog"])

        # Explicit target selection by dialog_id
        req_targeted = {"action": "observe", "session_id": "test-session", "dialog_id": 3000}
        res_targeted = execute(self.root, req_targeted, backend=self.backend)
        self.assertTrue(res_targeted["ok"])
        self.assertEqual(res_targeted["dialog"]["hwnd"], 3000)

    def test_layout_digest_deterministic_and_sensitive_to_changes(self):
        d1 = dialog_digest(self.dialog_window, self.controls)
        d2 = dialog_digest(self.dialog_window, self.controls)
        self.assertEqual(d1, d2)

        # Modify button text
        mutated_controls = [dict(c) for c in self.controls]
        mutated_controls[2]["text"] = "Yes"
        d3 = dialog_digest(self.dialog_window, mutated_controls)
        self.assertNotEqual(d1, d3)

    def test_act_bm_click_success(self):
        digest = dialog_digest(self.dialog_window, self.controls)
        request = {
            "action": "act",
            "session_id": "test-session",
            "control_id": 1,
            "dialog_hwnd": self.dialog_hwnd,
            "button_hwnd": 2003,
            "expected_layout_digest": digest,
            "method": "BM_CLICK",
            "timeout_ms": 2000,
        }
        result = execute(self.root, request, backend=self.backend)
        self.assertTrue(result["ok"])
        self.assertEqual(result["state"], "SUCCEEDED")
        self.assertEqual(result["control"]["control_id"], 1)
        self.assertEqual(result["control"]["standard_id_name"], "IDOK")
        self.assertEqual(len(self.backend.sent_actions), 1)
        self.assertEqual(self.backend.sent_actions[0]["method"], "BM_CLICK")
        self.assertEqual(self.backend.sent_actions[0]["button_hwnd"], 2003)

    def test_act_wm_command_success(self):
        digest = dialog_digest(self.dialog_window, self.controls)
        request = {
            "action": "act",
            "session_id": "test-session",
            "control_id": 2,
            "dialog_hwnd": self.dialog_hwnd,
            "button_hwnd": 2004,
            "expected_layout_digest": digest,
            "method": "WM_COMMAND",
        }
        result = execute(self.root, request, backend=self.backend)
        self.assertTrue(result["ok"])
        self.assertEqual(result["state"], "SUCCEEDED")
        self.assertEqual(result["control"]["control_id"], 2)
        self.assertEqual(self.backend.sent_actions[0]["method"], "WM_COMMAND")
        self.assertEqual(self.backend.sent_actions[0]["dialog_hwnd"], self.dialog_hwnd)

    def test_act_refuses_when_dialog_closed_or_stale(self):
        request = {
            "action": "act",
            "session_id": "test-session",
            "control_id": 1,
            "dialog_hwnd": 8888,  # non-existent HWND
            "expected_layout_digest": "any-digest",
        }
        result = execute(self.root, request, backend=self.backend)
        self.assertFalse(result["ok"])
        self.assertEqual(result["state"], "REFUSED_BEFORE_INPUT")
        self.assertIn("no longer visible", result["reason"])
        self.assertEqual(len(self.backend.sent_actions), 0)

    def test_act_refuses_on_layout_digest_mismatch(self):
        request = {
            "action": "act",
            "session_id": "test-session",
            "control_id": 1,
            "dialog_hwnd": self.dialog_hwnd,
            "button_hwnd": 2003,
            "expected_layout_digest": "0" * 64,
        }
        result = execute(self.root, request, backend=self.backend)
        self.assertFalse(result["ok"])
        self.assertEqual(result["state"], "REFUSED_BEFORE_INPUT")
        self.assertIn("controls changed", result["reason"])
        self.assertEqual(len(self.backend.sent_actions), 0)

    def test_act_requires_observed_layout_digest(self):
        for value in (None, "", "not-a-sha256"):
            request = dict(action="act", session_id="test-session", control_id=1,
                           dialog_hwnd=self.dialog_hwnd, expected_layout_digest=value)
            result = execute(self.root, request, backend=self.backend)
            self.assertEqual(result["state"], "REFUSED_BEFORE_INPUT")
            self.assertIn("expected_layout_digest", result["reason"])
        self.assertEqual(self.backend.sent_actions, [])

    def test_act_refuses_disabled_button(self):
        # Disable OK button
        self.controls[2]["enabled"] = False
        digest = dialog_digest(self.dialog_window, self.controls)
        request = {
            "action": "act",
            "session_id": "test-session",
            "control_id": 1,
            "dialog_hwnd": self.dialog_hwnd,
            "button_hwnd": 2003,
            "expected_layout_digest": digest,
        }
        result = execute(self.root, request, backend=self.backend)
        self.assertFalse(result["ok"])
        self.assertEqual(result["state"], "REFUSED_BEFORE_INPUT")
        self.assertIn("disabled", result["reason"])
        self.assertEqual(len(self.backend.sent_actions), 0)

    def test_act_refuses_stale_or_moved_button_hwnd(self):
        digest = dialog_digest(self.dialog_window, self.controls)
        request = {
            "action": "act",
            "session_id": "test-session",
            "control_id": 1,
            "dialog_hwnd": self.dialog_hwnd,
            "button_hwnd": 7777,  # button recreated with new HWND
            "expected_layout_digest": digest,
        }
        result = execute(self.root, request, backend=self.backend)
        self.assertFalse(result["ok"])
        self.assertEqual(result["state"], "REFUSED_BEFORE_INPUT")
        self.assertIn("HWND changed", result["reason"])
        self.assertEqual(len(self.backend.sent_actions), 0)

    def test_act_refuses_non_button_control(self):
        digest = dialog_digest(self.dialog_window, self.controls)
        request = {
            "action": "act",
            "session_id": "test-session",
            "control_id": 65535,  # Static label
            "dialog_hwnd": self.dialog_hwnd,
            "button_hwnd": 2001,
            "expected_layout_digest": digest,
        }
        result = execute(self.root, request, backend=self.backend)
        self.assertFalse(result["ok"])
        self.assertEqual(result["state"], "REFUSED_BEFORE_INPUT")
        self.assertIn("not standard Windows button", result["reason"])
        self.assertEqual(len(self.backend.sent_actions), 0)

    def test_act_handles_timeout_as_unknown(self):
        def timeout_hook(record):
            raise TimeoutError("SendMessageTimeoutW timed out after 3000ms")

        self.backend.action_hook = timeout_hook
        digest = dialog_digest(self.dialog_window, self.controls)
        request = {
            "action": "act",
            "session_id": "test-session",
            "control_id": 1,
            "dialog_hwnd": self.dialog_hwnd,
            "button_hwnd": 2003,
            "expected_layout_digest": digest,
        }
        result = execute(self.root, request, backend=self.backend)
        self.assertFalse(result["ok"])
        self.assertEqual(result["state"], "UNKNOWN")
        self.assertIn("timed out", result["error"])
        self.assertIn("do not retry automatically", result["error"])

    def test_act_handles_winerror_as_unknown(self):
        def error_hook(record):
            raise OSError("Access is denied")

        self.backend.action_hook = error_hook
        digest = dialog_digest(self.dialog_window, self.controls)
        request = {
            "action": "act",
            "session_id": "test-session",
            "control_id": 1,
            "dialog_hwnd": self.dialog_hwnd,
            "button_hwnd": 2003,
            "expected_layout_digest": digest,
        }
        result = execute(self.root, request, backend=self.backend)
        self.assertFalse(result["ok"])
        self.assertEqual(result["state"], "UNKNOWN")
        self.assertIn("Access is denied", result["error"])


if __name__ == "__main__":
    unittest.main()
