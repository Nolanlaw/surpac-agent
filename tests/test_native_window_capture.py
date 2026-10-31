import base64
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tools")]
from PIL import Image
from surpac_bridge.java_controls import validate_request
from surpac_bridge.java_control_service import JavaControlService

SID = "sp-window-test"


class NativeWindowCaptureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cwd = self.root / "runs/owned"
        self.cwd.mkdir(parents=True)
        (self.cwd / "owned_launch.json").write_text(json.dumps({"execution_desktop": "SurpacNative_test"}), encoding="utf8")
        stream = io.BytesIO()
        Image.new("RGB", (2, 2), (23, 67, 89)).save(stream, format="PNG")
        self.png = stream.getvalue()
        self.raw = dict(window_id=123, window={"window_id": 123, "title": "Variogram", "class": "SunAwtFrame"},
                        png_base64=base64.b64encode(self.png).decode("ascii"),
                        pid=77, process_start_time=134378704358462851, physical_input_sent=False,
                        input_desktop_switch_sent=False, foreground_forced=False)
        self.runner = Mock(return_value=self.raw)
        self.service = JavaControlService(self.root, runner=self.runner)
        self.service._binding = Mock(return_value={"cwd": str(self.cwd)})

    def test_only_an_explicit_window_is_admitted_for_readonly_capture(self):
        validate_request({"session_id": SID, "action": "capture", "window_id": 123})
        for values in ({}, {"window_id": True}, {"window_id": -1}, {"window_id": 123, "target": {}},
                       {"window_id": 123, "text": "anything"}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                validate_request({"session_id": SID, "action": "capture", **values})

    def test_snapshot_uses_actual_png_hash_dimensions_and_owned_window(self):
        result = self.service.capture(SID, 123)
        self.runner.assert_called_once_with({"session_id": SID, "action": "capture", "window_id": 123})
        self.assertEqual((result["image"]["width"], result["image"]["height"]), (2, 2))
        self.assertEqual(result["image"]["sha256"], hashlib.sha256(self.png).hexdigest())
        self.assertEqual((self.root / result["image"]["artifact"]).read_bytes(), self.png)
        self.assertEqual(result["window"]["window_id"], 123)
        self.assertFalse(result["physical_input_sent"])
        self.assertFalse(result["input_desktop_switch_sent"])
        self.assertEqual(result["source_identity"]["start_time"], "134378704358462851")
        self.assertNotIn("png_base64", result)

    def test_two_read_snapshots_never_overwrite_the_first(self):
        first = self.service.capture(SID, 123)
        second = self.service.capture(SID, 123)
        self.assertNotEqual(first["capture_id"], second["capture_id"])
        self.assertEqual((self.root / first["image"]["artifact"]).read_bytes(), self.png)

    def test_wrong_window_or_invalid_image_does_not_claim_a_snapshot(self):
        for raw in (dict(self.raw, window_id=456), dict(self.raw, png_base64="not base64"),
                    dict(self.raw, png_base64=base64.b64encode(b"not a PNG").decode("ascii"))):
            self.runner.return_value = raw
            with self.subTest(raw_window=raw["window_id"]), self.assertRaises((ValueError, RuntimeError)):
                self.service.capture(SID, 123)

    def test_input_desktop_binding_refuses_before_calling_the_helper(self):
        (self.cwd / "owned_launch.json").write_text(json.dumps({"execution_desktop": "Default"}), encoding="utf8")
        with self.assertRaisesRegex(ValueError, "private-desktop"):
            self.service.capture(SID, 123)
        self.runner.assert_not_called()

    def test_timeout_releases_control_reservation_and_never_uses_input(self):
        self.runner.side_effect = subprocess.TimeoutExpired("owned helper", 25)
        with self.assertRaisesRegex(RuntimeError, "timed out"):
            self.service.capture(SID, 123)
        self.runner.side_effect = None
        result = self.service.capture(SID, 123)
        self.assertFalse(result["physical_input_sent"])
