"""Graphical inputs resolve native identities and terminate finite input streams."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tools")]
from surpac_bridge.native_graphics_parameters import GraphicsParameters, REF, describe_graphics_parameters
from surpac_bridge.native_parameters import render_body


class GraphicsParametersTests(unittest.TestCase):
    def table(self, columns, rows):
        return dict(columns=list(columns), rows=rows)

    def test_reference_uses_fresh_coordinates_once_per_layer(self):
        calls = []
        point = dict(string_id=17, segment_index=0, point_index=1, x=6.25, y=6.5, z=7.75)
        snapshot = dict(layer="work.str", digest="a" * 64, geometry=[point])
        def reader(layer):
            calls.append(layer)
            return snapshot
        row = ["work.str", "a" * 64, 17, 0, 1]
        plan = GraphicsParameters({"select_point": self.table(REF, [row, row]), "radius": 10})
        body, resolved = plan.render(reader)
        self.assertEqual(calls, ["work.str"])
        self.assertEqual(plan.normal, {"radius": 10})
        self.assertEqual([r["xyz"] for r in resolved], [[6.25, 6.5, 7.75]] * 2)
        self.assertIn('select_point=table {_action objectx objecty objectz}', body)
        self.assertIn('{"apply" "6.25" "6.5" "7.75"}', body)
        self.assertIn('{"cancel" "0" "0" "0"}', body)
        self.assertNotIn("work.str", body)
        self.assertNotIn('_action=', body)

    def test_raw_coordinate_batch_needs_no_reader_or_function_specific_macro(self):
        plan = GraphicsParameters({"digitise_point": self.table(["objectx", "objecty", "objectz"], [[1, 2, 3]])})
        body, resolved = plan.render()
        self.assertEqual(resolved, [])
        self.assertFalse(plan.requires_readback)
        self.assertIn('digitise_point=table {_action objectx objecty objectz} {{"apply" "1.0" "2.0" "3.0"} {"cancel" "0" "0" "0"}}', body)
        self.assertIn('select_point=table {_action objectx objecty objectz} {{"cancel" "0" "0" "0"}}', body)

    def test_stale_digest_or_missing_identity_refuses_instead_of_guessing_xyz(self):
        plan = GraphicsParameters({"select_point": self.table(REF, [["work", "a" * 64, 17, 0, 1]])})
        for snapshot in (dict(layer="work", digest="b" * 64, geometry=[]),
                         dict(layer="other", digest="a" * 64, geometry=[]),
                         dict(layer="work", digest="a" * 64, geometry=[])):
            with self.subTest(snapshot=snapshot), self.assertRaises(ValueError):
                plan.render(lambda layer: snapshot)

    def test_nonfinite_script_columns_and_bad_ids_are_rejected(self):
        for value in (float("nan"), float("inf"), True, '1;exec bad'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                GraphicsParameters({"select_point": self.table(["objectx", "objecty", "objectz"], [[value, 0, 0]])})
        for columns in (["objectx", "objecty", "objectz", "_action"], ["objectx", "objectx", "objectz"]):
            with self.subTest(columns=columns), self.assertRaises(ValueError):
                GraphicsParameters({"select_point": self.table(columns, [[0] * len(columns)])})
        with self.assertRaises(ValueError):
            GraphicsParameters({"select_point": self.table(REF, [["work", "a" * 64, 17, 0., 1]])})

    def test_world_drag_reference_retains_explicit_delta(self):
        plan = GraphicsParameters({"world_drag": self.table(REF + ("dx", "dy", "dz"),
            [["work", "a" * 64, 17, 0, 0, 2, -3, 0]])})
        body, _ = plan.render(lambda layer: dict(layer="work", digest="a" * 64,
            geometry=[dict(string_id=17, segment_index=0, point_index=0, x=10, y=20, z=30)]))
        self.assertIn('world_drag=table {_action objectx objecty objectz dx dy dz} {{"apply" "10" "20" "30" "2.0" "-3.0" "0.0"} {"cancel" "0" "0" "0" "0" "0" "0"}}', body)

    def test_window_input_is_native_normalised_not_host_pixels(self):
        with self.assertRaises(ValueError):
            GraphicsParameters({"window_drag": self.table(["winx1", "winy1", "winx2", "winy2"], [[0, 0, 999, 500]])})
        columns = ["winx", "winy", "objectx", "objecty", "objectz"]
        for kind in ("select_point", "digitise_point", "select_triangle"):
            self.assertIn(columns, describe_graphics_parameters()["kinds"][kind])
            body, _ = GraphicsParameters({kind: self.table(columns, [[0.04, 0.16, 1012, 2015, 104]])}).render()
            self.assertIn("_action winx winy objectx objecty objectz", body)
            self.assertIn('{"apply" "0.04" "0.16" "1012.0" "2015.0" "104.0"}', body)
            with self.assertRaises(ValueError):
                GraphicsParameters({kind: self.table(columns, [[520, 230, 1012, 2015, 104]])})

    def test_recorded_blast_drag_modes_and_combined_window_coordinates(self):
        columns = ["objectx", "objecty", "objectz", "dx", "dy", "dz", "function"]
        plan = GraphicsParameters({"world_drag": self.table(columns,
            [[10, 20, 30, 15, 0, 0, "rotate"], [10, 20, 30, 2, -3, 0, "drag"],
             [0, 0, 0, 0, 0, 0, "complete"]]),
            "window_drag": self.table(["winx1", "winy1", "winx2", "winy2",
                                       "objectx1", "objecty1", "objectz1", "objectx2", "objecty2", "objectz2"],
                                      [[-.2, .3, .4, -.5, 10, 20, 30, 20, 40, 30]])})
        body, _ = plan.render()
        self.assertIn('"rotate"', body)
        self.assertIn('"drag"', body)
        self.assertIn('"complete"', body)
        self.assertIn('winx1 winy1 winx2 winy2 objectx1 objecty1 objectz1 objectx2 objecty2 objectz2', body)

    def test_drag_modes_are_closed_literals_and_not_available_on_other_selectors(self):
        for mode in ("complete;exec bad", "[exit]", "arbitrary", 1):
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                GraphicsParameters({"world_drag": self.table(
                    ["objectx", "objecty", "objectz", "dx", "dy", "dz", "function"], [[0, 0, 0, 0, 0, 0, mode]])})
        with self.assertRaises(ValueError):
            GraphicsParameters({"select_point": self.table(["objectx", "objecty", "objectz", "function"], [[0, 0, 0, "complete"]])})

    def test_digitise_mode_changes_are_separate_from_coordinate_events(self):
        plan = GraphicsParameters({"digitise_point": self.table(
            ["objectx", "objecty", "objectz", "snap_mode", "snap_projection"],
            [[1, 2, 3, "off", "off"], [4, 5, 6, "point", "on"]])})
        body, _ = plan.render()
        self.assertIn('digitise_point={{_action="apply" snap_mode="off"}', body)
        self.assertIn('{_action="apply" objectx="1.0" objecty="2.0" objectz="3.0" snap_projection="off"}', body)
        self.assertIn('{_action="apply" snap_mode="point"}', body)
        self.assertIn('{_action="apply" objectx="4.0" objecty="5.0" objectz="6.0" snap_projection="on"}', body)
        self.assertIn('{_action="cancel"}', body)
        with self.assertRaises(ValueError):
            GraphicsParameters({"digitise_point": self.table(
                ["objectx", "objecty", "objectz", "snap_mode"], [[1, 2, 3, "off;exec bad"]])})

    def test_graphics_displays_unknown_forms_with_explicit_finite_selector_cancellation(self):
        ordinary = render_body({"frm1": []}, mode="apply")
        batch = render_body({"frm1": []}, mode="apply", finite_graphics=True)
        self.assertTrue(ordinary.startswith('_action="display"\n_error="display"\n_missing="display"'))
        self.assertFalse(batch.startswith('_action='))
        self.assertTrue(batch.startswith('_missing="display"\n_error="display"\n'))
        self.assertIn('_missing="display"', batch)
        self.assertIn('_error="display"', batch)
        self.assertIn('frm1={{_action="display"', batch)
        self.assertEqual(GraphicsParameters({}).render(), ("", []))


if __name__ == "__main__":
    unittest.main()
