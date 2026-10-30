"""Graphical inputs resolve native identities and terminate finite input streams."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tools")]
from surpac_bridge.native_graphics_parameters import GraphicsParameters, REF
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
        self.assertIn('select_point=table {objectx objecty objectz}', body)
        self.assertIn('{"6.25" "6.5" "7.75"}', body)
        self.assertNotIn("work.str", body)
        self.assertNotIn('_action=', body)

    def test_raw_coordinate_batch_needs_no_reader_or_function_specific_macro(self):
        plan = GraphicsParameters({"digitise_point": self.table(["objectx", "objecty", "objectz"], [[1, 2, 3]])})
        body, resolved = plan.render()
        self.assertEqual(resolved, [])
        self.assertFalse(plan.requires_readback)
        self.assertEqual(body, 'digitise_point=table {objectx objecty objectz} {{"1.0" "2.0" "3.0"}}')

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
        self.assertEqual(body, 'world_drag=table {objectx objecty objectz dx dy dz} {{"10" "20" "30" "2.0" "-3.0" "0.0"}}')

    def test_window_input_is_native_normalised_not_host_pixels(self):
        with self.assertRaises(ValueError):
            GraphicsParameters({"window_drag": self.table(["winx1", "winy1", "winx2", "winy2"], [[0, 0, 999, 500]])})

    def test_graphics_uses_native_exhaustion_defaults_and_keeps_omitted_known_forms_interactive(self):
        ordinary = render_body({"frm1": []}, mode="apply")
        batch = render_body({"frm1": []}, mode="apply", finite_graphics=True)
        self.assertTrue(ordinary.startswith('_action="display"\n_error="display"\n_missing="display"'))
        self.assertFalse(batch.startswith('_action='))
        self.assertIn('frm1={{_action="display"', batch)


if __name__ == "__main__":
    unittest.main()
