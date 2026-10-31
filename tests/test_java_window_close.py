"""Normal owned-window close must not become host input or forced termination."""
from pathlib import Path
from types import SimpleNamespace
import ctypes
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from surpac_bridge import java_controls as controls


class WindowCloseTests(unittest.TestCase):
    def request(self, **changes):
        value = dict(session_id="owned-test", action="close_window", window_id=123,
            expected_layout_digest="a" * 64,
            target=dict(path=[], name="Surpac work copy", role="frame"))
        return dict(value, **changes)

    def test_close_requires_exact_observed_root_without_input_payload(self):
        controls.validate_request(self.request())
        for changes in (dict(window_id=None), dict(expected_layout_digest=None),
                        dict(text="discard"), dict(action_name="click"),
                        dict(target=dict(path=[1], name="Button", role="frame")),
                        dict(target=dict(path=[], name="Button", role="push button"))):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                controls.validate_request(self.request(**changes))

    def client(self):
        value = object.__new__(controls.JabClient)
        value.pid, value.start_time = 777, 456
        value.windows = lambda: [dict(window_id=123, title="Surpac work copy", **{"class": "SunAwtFrame"})]
        sent = []

        def owner(hwnd, pointer):
            ctypes.cast(pointer, ctypes.POINTER(controls.W.DWORD))[0] = 777
            return 17

        value.u = SimpleNamespace(GetWindowThreadProcessId=owner,
            IsWindowEnabled=lambda hwnd: True,
            PostMessageW=lambda *args: sent.append(args) or True)
        return value, sent

    def test_normal_close_only_queues_wm_close_and_does_not_claim_exit(self):
        client, sent = self.client()
        with patch.object(controls, "_process_identity", return_value=(777, 456, "surpac2.exe")):
            result = client.request_close(123)
        self.assertEqual(sent, [(123, 0x0010, 0, 0)])
        self.assertTrue(result["close_requested"])
        self.assertFalse(result["window_closed_verified"])
        self.assertFalse(result["physical_input_sent"])

    def test_stale_generation_foreign_window_and_modal_never_receive_close(self):
        for failure in ("generation", "window", "modal"):
            client, sent = self.client()
            if failure == "window":
                client.windows = lambda: []
            if failure == "modal":
                client.u.IsWindowEnabled = lambda hwnd: False
            identity = (777, 999 if failure == "generation" else 456, "surpac2.exe")
            with self.subTest(failure=failure), patch.object(controls, "_process_identity", return_value=identity):
                with self.assertRaises(ValueError):
                    client.request_close(123)
            self.assertEqual(sent, [])


if __name__ == "__main__":
    unittest.main()
