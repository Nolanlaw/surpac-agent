"""A view address must remain attached to the real geometry it observed."""
import copy
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tools"), str(ROOT / "tests")]
from surpac_bridge.session_commands import SessionCommands
from surpac_bridge.viewport_editing import query_view_vertices
from test_session_commands import NativeFixture
from test_view_ray import viewport
from native_capture_mcp import CaptureInput, ViewVerticesInput
from session_mcp_tools import PreviewInput


class ViewportEditingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.native = NativeFixture()
        self.native.layers["base"] = [dict(string_id=1, segment_index=0, point_index=i,
            x=x, y=y, z=z, d1=f"point-{i}", d100="retained")
            for i, (x, y, z) in enumerate(((2., 2., 0.), (5., 5., 0.), (8., 2., 1.)))]
        self.original = copy.deepcopy(self.native.layers["base"])

        def invoke(action, arguments, receipt):
            if action == "capture_view":
                self.native.calls.append(action)
                Image.new("RGB", (100, 100), "white").save(arguments["path"])
                return dict(status="OK", outputs=dict(viewport(), image_path=arguments["path"]))
            return self.native(action, arguments, receipt)

        self.manager = SessionCommands(self.root, "sp-test", invoke)
        self.binding = patch("surpac_bridge.java_controls.owned_binding", return_value={})
        self.binding.start()
        self.addCleanup(self.binding.stop)
        self.state = self.manager.object_state("base")
        self.target = {k: self.state[k] for k in ("session_id", "layer", "digest")}

    def capture(self):
        result = self.manager.capture_view("capture", "base", self.state["digest"])
        self.assertEqual(result["state"], "SUCCEEDED", result)
        return result

    def preview(self, capture, command="drag"):
        return self.manager.preview(command, self.target, "drag_point_in_view",
            string_id=1, segment_index=0, point_index=1, capture_command_id="capture",
            expected_image_sha256=capture["image"]["sha256"],
            end_pixel=[69.5, 29.5], constraint="XY")

    def test_image_address_to_preview_apply_save_reopen_and_exact_repeat(self):
        capture = self.capture()
        query = query_view_vertices(self.manager, self.target, "capture",
                                    capture["image"]["sha256"], [49.5, 49.5])
        self.assertFalse(query["physical_input_used"])
        self.assertFalse(query["native_gui_selection_changed"])
        self.assertEqual(query["target"], self.target)
        result = self.preview(capture)
        point = result["candidate"]["geometry"][1]
        self.assertEqual((point["x"], point["y"], point["z"]), (7., 7., 0.))
        self.assertEqual(point["d100"], "retained")
        applied = self.manager.apply("apply", "drag")
        saved = self.manager.save_copy("save", applied["applied"])
        self.assertTrue(saved["native_reopen_verified"])
        self.assertEqual(saved["reopened"]["geometry"], result["candidate"]["geometry"])
        self.assertEqual(self.native.layers["base"], self.original)
        calls = list(self.native.calls)
        self.assertEqual(self.preview(capture), result)
        self.assertEqual(self.native.calls, calls)

    def test_unbound_image_cannot_be_used_for_geometry_edit(self):
        capture = self.manager.capture_view("capture")
        with self.assertRaisesRegex(ValueError, "bound"):
            self.preview(capture)
        self.assertNotIn("create_string", self.native.calls)

    def test_drag_segment_uses_an_explicit_anchor_and_preserves_shape(self):
        capture = self.capture()
        result = self.manager.preview("segment", self.target, "drag_segment_in_view",
            string_id=1, segment_index=0, point_index=1, capture_command_id="capture",
            expected_image_sha256=capture["image"]["sha256"], end_pixel=[69.5, 29.5], constraint="XY")
        self.assertEqual(result["view_drag"]["scope"], "segment")
        for before, after in zip(self.original, result["candidate"]["geometry"]):
            self.assertAlmostEqual(after["x"] - before["x"], 2.)
            self.assertAlmostEqual(after["y"] - before["y"], 2.)
            self.assertEqual(after["z"], before["z"])
            self.assertEqual(after["d100"], before["d100"])

    def test_image_tamper_is_rejected_before_native_candidate(self):
        capture = self.capture()
        (self.root / capture["image"]["artifact"]).write_bytes(b"changed pixels")
        with self.assertRaises(ValueError):
            self.preview(capture)
        self.assertNotIn("create_string", self.native.calls)

    def test_later_geometry_cannot_reuse_old_view_address(self):
        capture = self.capture()
        self.native.layers["base"][1]["z"] += 1
        with self.assertRaisesRegex(ValueError, "Stale"):
            self.preview(capture)
        self.assertNotIn("create_string", self.native.calls)

    def test_capture_requires_current_digest_and_both_binding_fields(self):
        with self.assertRaises(ValueError):
            self.manager.capture_view("missing", layer="base")
        with self.assertRaisesRegex(ValueError, "Stale"):
            self.manager.capture_view("old", "base", "0" * 64)
        self.assertNotIn("capture_view", self.native.calls)

    def test_closed_vertex_move_keeps_ring_closed_and_each_description(self):
        rows = self.native.layers["base"]
        rows.append(dict(rows[0], point_index=3, d1="closing-record"))
        state = self.manager.object_state("base")
        result = self.manager.preview("ring", state, "move_point", string_id=1,
                                      segment_index=0, point_index=0, x=3., y=4., z=2.)
        candidate = result["candidate"]["geometry"]
        self.assertEqual([candidate[0][k] for k in "xyz"], [candidate[-1][k] for k in "xyz"])
        self.assertEqual(candidate[0]["d1"], "point-0")
        self.assertEqual(candidate[-1]["d1"], "closing-record")

    def test_public_schemas_expose_view_drag_without_accepting_scripts(self):
        CaptureInput(session_id="sp-test", command_id="capture", layer="base",
                     expected_digest=self.state["digest"])
        ViewVerticesInput(target=self.target, capture_command_id="capture",
                          expected_image_sha256="0" * 64, pixel=[50., 50.])
        values = dict(session_id="sp-test", command_id="drag", target=self.target,
                      change=dict(operation="drag_point_in_view", string_id=1, segment_index=0,
                                  point_index=1, capture_command_id="capture",
                                  expected_image_sha256="0" * 64, end_pixel=[60., 40.], constraint="XY"))
        PreviewInput.model_validate(values)
        values["change"]["script"] = "arbitrary Tcl"
        with self.assertRaises(ValueError):
            PreviewInput.model_validate(values)

    def test_native_rounding_reports_project_units_without_claiming_lossless_coordinates(self):
        from surpac_bridge.session_commands import read_native_string, write_native_string
        self.native.layers["base"][1]["z"] = 0.2759635497684272
        original_invoke = self.manager.invoke

        def rounded_export(action, arguments, receipt):
            result = original_invoke(action, arguments, receipt)
            if action == "export_string":
                path = Path(arguments["path"])
                values = read_native_string(path)
                for row in values:
                    for axis in "xyz":
                        row[axis] = round(row[axis], 3)
                write_native_string(path, values)
            return result

        self.manager.invoke = rounded_export
        state = self.manager.object_state("base")
        saved = self.manager.save_copy("rounded-save", state)
        summary = saved["persistence"]
        self.assertFalse(summary["exact_coordinate_roundtrip"])
        self.assertAlmostEqual(summary["max_xyz_error_project_units"], .276 - .2759635497684272)
        self.assertEqual(summary["physical_unit"], "NOT_PROVIDED")
        self.assertEqual(saved["reopened"]["geometry"][1]["z"], .276)
        self.assertNotIn("max_xyz_error_m", saved["reopened"]["checks"])
        self.assertIn("Coordinate rounding occurred", summary["report_text"])


if __name__ == "__main__":
    unittest.main()
