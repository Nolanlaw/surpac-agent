"""Keep multi-window discovery separate from an actionable UI observation."""
from pathlib import Path
from types import SimpleNamespace
import json
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
(ROOT / ".tmp_test").mkdir(exist_ok=True)
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tools")]
from surpac_bridge import java_controls
from surpac_bridge.java_control_service import JavaControlService

WINDOWS = [
    dict(window_id=101, title="Variogram modelling", **{"class": "SunAwtFrame"}),
    dict(window_id=202, title="Surpac graphics", **{"class": "SunAwtFrame"}),
]


class WindowClient:
    """Only the external accessibility adapter is doubled."""
    available = WINDOWS

    def __init__(self, identity, launch):
        self.vm = SimpleNamespace(value=7)
        self.dll_path = Path("C:/Surpac/Java/WindowsAccessBridge-64.dll")

    def windows(self):
        return self.available

    def attach(self, window):
        return window

    def observe(self, context):
        return [dict(path=[], name=str(context), description="", role="frame", children=0,
                     states="enabled,visible,showing", action=False, text=False, selection=False)], False


class NativeWindowSelectionTest(unittest.TestCase):
    def test_unavailable_combo_selection_does_not_hide_unrelated_editable_fields(self):
        client = object.__new__(java_controls.JabClient)
        client.vm = SimpleNamespace(value=7)
        def info(context):
            return SimpleNamespace(name={1:"Native form",2:"Empty attribute list",3:"Bench height"}[context],
                description="", role_en_US={1:"dialog",2:"combo box",3:"text"}[context],
                states_en_US="enabled,visible,showing,editable", childrenCount=2 if context == 1 else 0,
                accessibleAction=False, accessibleText=context == 3, accessibleSelection=context == 2)
        client.info = info
        client.text = lambda context: "10"
        def unavailable(context):
            raise ValueError("Java selection changed while reading; observe again")
        client.selection = unavailable
        client.jab = SimpleNamespace(releaseJavaObject=lambda *args: None,
            getAccessibleChildFromContext=lambda vm, context, index: (2,3)[index])
        nodes, truncated = client.observe(1)
        self.assertFalse(truncated)
        self.assertEqual(nodes[2]["value"], "10")
        self.assertNotIn("selected_items", nodes[1])
        self.assertFalse(nodes[1]["selection_readback_available"])
        self.assertIn("changed", nodes[1]["selection_readback_error"])

    def run_native(self, request, windows=WINDOWS):
        launch = dict(execution_desktop="SurpacNative_test")
        with patch.object(java_controls, "owned_binding", return_value=({"identity": {}}, launch)), \
             patch.object(java_controls, "JabClient", WindowClient), \
             patch.object(WindowClient, "available", windows):
            return java_controls.execute(ROOT, request)

    def test_two_frames_return_candidates_without_picking_one(self):
        result = self.run_native(dict(session_id="window-test", action="observe"))
        self.assertEqual(result["state"], "WINDOW_SELECTION_REQUIRED")
        self.assertEqual(result["windows"], WINDOWS)
        self.assertNotIn("window_id", result)
        self.assertNotIn("nodes", result)
        self.assertFalse(result["physical_input_sent"])

    def test_explicit_target_observes_only_that_owned_frame(self):
        result = self.run_native(dict(session_id="window-test", action="observe", window_id=202))
        self.assertEqual(result["window_id"], 202)
        self.assertEqual(result["nodes"][0]["name"], "202")

    def test_stale_explicit_window_never_falls_back_to_another_frame(self):
        with self.assertRaisesRegex(ValueError, "window_id"):
            self.run_native(dict(session_id="window-test", action="observe", window_id=999))

    def test_blocking_modal_remains_the_default_before_multiple_frames(self):
        modal = dict(window_id=303, title="Native form", **{"class": "SunAwtDialog"})
        result = self.run_native(dict(session_id="window-test", action="observe"), WINDOWS + [modal])
        self.assertEqual(result["window_id"], 303)


class WindowSelectionServiceTest(unittest.TestCase):
    def test_discovery_has_no_actionable_snapshot_and_retains_lease(self):
        with tempfile.TemporaryDirectory(dir=ROOT / ".tmp_test") as tmp:
            root, sid = Path(tmp), "window-service-test"
            work = root / "runs/work"
            work.mkdir(parents=True)
            bound = root / "runs/surpac-session" / sid
            bound.mkdir(parents=True)
            identity = dict(pid=777, start_time=1234567, executable="C:/Surpac/surpac2.exe")
            (bound / "binding.json").write_text(json.dumps(dict(session_id=sid, cwd=str(work), identity=identity)), encoding="utf8")
            (work / "owned_launch.json").write_text(json.dumps(dict(owned=True, pid=777,
                execution_desktop="SurpacNative_test")), encoding="utf8")

            def semantic(request):
                if request.get("window_id") is None:
                    return dict(state="WINDOW_SELECTION_REQUIRED", windows=WINDOWS,
                                physical_input_sent=False, input_desktop_switch_sent=False)
                self.assertEqual(request["window_id"], 101)
                return dict(window_id=101, windows=WINDOWS, nodes=[],
                            layout_digest=java_controls.layout_digest([]), truncated=False)

            service = JavaControlService(root, runner=semantic)
            service.begin(sid)
            with patch.object(java_controls, "_process_identity", return_value=(777, 1234567, "C:/Surpac/surpac2.exe")):
                discovery = service.observe(sid)
                self.assertEqual(discovery["state"], "WINDOW_SELECTION_REQUIRED")
                self.assertEqual(discovery["windows"], WINDOWS)
                self.assertNotIn("observation_id", discovery)
                observations = root / "runs/java-controls" / sid / "observations"
                self.assertFalse(observations.exists())
                self.assertTrue((root / "runs/.native.lock").exists())

                observed = service.observe(sid, window_id=101)
                self.assertEqual(observed["window_id"], 101)
                self.assertEqual(len(list(observations.glob("*.json"))), 1)
                ended = service.end(sid, observed["observation_id"])
                self.assertEqual(ended["state"], "ENDED")
                self.assertTrue(ended["native_module_context_requires_review"])
                self.assertEqual(ended["native_windows_after_end"], WINDOWS)
                self.assertIn("module", ended["next_action"])
                self.assertFalse((root / "runs/.native.lock").exists())


if __name__ == "__main__":
    unittest.main()
