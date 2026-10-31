"""Cancel must remain scoped to a live owned private window, never host input."""
from pathlib import Path
from types import SimpleNamespace
import ctypes
import sys
import tempfile
import json
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from surpac_bridge import java_controls as controls
from surpac_bridge.java_control_service import JavaControlService


class InteractionCancelTests(unittest.TestCase):
    def request(self, **changes):
        return dict(dict(session_id="owned-test", action="cancel_interaction", window_id=123,
                    expected_layout_digest="a" * 64,
                    target=dict(path=[], name="Work copy", role="frame")), **changes)

    def test_only_an_observed_root_accepts_fixed_cancel(self):
        controls.validate_request(self.request())
        for changes in (dict(window_id=None), dict(text="Escape"), dict(action_name="click"),
                        dict(target=dict(path=[0], name="Canvas", role="frame")),
                        dict(target=dict(path=[], name="Cancel", role="push button"))):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                controls.validate_request(self.request(**changes))

    def client(self, focus=123, focus_pid=777, focus_thread=17, child=True):
        client = object.__new__(controls.JabClient)
        client.pid, client.start_time = 777, 456
        client.windows = lambda: [dict(window_id=123, title="Work copy", **{"class": "SunAwtFrame"})]
        sent = []

        def owner(hwnd, pointer):
            value = 777 if hwnd == 123 else focus_pid
            ctypes.cast(pointer, ctypes.POINTER(controls.W.DWORD))[0] = value
            return 17 if hwnd == 123 else focus_thread

        def gui(thread, pointer):
            ctypes.cast(pointer, ctypes.POINTER(controls.GuiThreadInfo))[0].hwndFocus = focus
            return True

        client.u = SimpleNamespace(GetWindowThreadProcessId=owner, GetGUIThreadInfo=gui,
            IsWindowEnabled=lambda hwnd: True, IsChild=lambda parent, target: child,
            PostMessageW=lambda *args: sent.append(args) or True)
        return client, sent

    def test_cancel_posts_only_one_escape_pair_without_claiming_finished(self):
        for focus in (123, 124):
            client, sent = self.client(focus=focus)
            with patch.object(controls, "_process_identity", return_value=(777, 456, "surpac2.exe")):
                result = client.request_cancel(123)
            self.assertEqual(sent, [(focus, 0x0100, 0x1B, 0x10001),
                                    (focus, 0x0101, 0x1B, 0xC0010001)])
            self.assertTrue(result["cancel_requested"])
            for flag in ("native_finished_verified", "physical_input_sent", "input_desktop_switch_sent", "foreground_forced"):
                self.assertFalse(result[flag])

    def test_missing_foreign_or_changed_focus_never_gets_messages(self):
        for options in (dict(focus=None), dict(focus=124, focus_pid=888),
                        dict(focus=124, focus_thread=18), dict(focus=124, child=False)):
            client, sent = self.client(**options)
            with self.subTest(options=options), patch.object(controls, "_process_identity", return_value=(777, 456, "surpac2.exe")):
                with self.assertRaises(ValueError):
                    client.request_cancel(123)
            self.assertEqual(sent, [])

    def test_reused_process_or_modal_never_gets_messages(self):
        for failure in ("before", "after", "modal"):
            client, sent = self.client()
            if failure == "modal":
                client.u.IsWindowEnabled = lambda hwnd: False
            first = (777, 999 if failure == "before" else 456, "surpac2.exe")
            second = (777, 999 if failure == "after" else 456, "surpac2.exe")
            with self.subTest(failure=failure), patch.object(controls, "_process_identity", side_effect=[first, second]):
                with self.assertRaises(ValueError):
                    client.request_cancel(123)
            self.assertEqual(sent, [])

    def test_service_dispatch_includes_cancel_and_keeps_host_boundary(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            launch = directory / "owned_launch.json"
            launch.write_text(json.dumps(dict(execution_desktop="SurpacNative_test")), encoding="utf8")
            service = object.__new__(JavaControlService)
            service._binding = lambda sid: dict(cwd=str(directory))
            received = []
            service.semantic_runner = lambda value: received.append(value) or dict(cancel_requested=True)
            result = service._call("owned-test", "cancel_interaction", window_id=123)
            self.assertTrue(result["cancel_requested"])
            self.assertEqual(received, [dict(session_id="owned-test", action="cancel_interaction", window_id=123)])
            launch.write_text(json.dumps(dict(execution_desktop="Default")), encoding="utf8")
            with self.assertRaises(ValueError):
                service._call("owned-test", "cancel_interaction", window_id=123)
            self.assertEqual(len(received), 1)


if __name__ == "__main__":
    unittest.main()
