"""Known analytic camera projections, overlaps and constrained movement."""
import copy
import math
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
from surpac_bridge.viewport_geometry import drag_vertex, pick_vertices
from test_view_ray import viewport


def rows():
    return [dict(string_id=9, segment_index=0, point_index=i, x=x, y=y, z=z,
                 d1=f"p-{i}", d100="unchanged")
            for i, (x, y, z) in enumerate(((5., 5., 0.), (5., 5., 1.), (8., 8., 0.)))]


class ViewportGeometryTests(unittest.TestCase):
    def test_overlapping_depths_and_truncation_are_kept_explicit(self):
        source = rows()
        untouched = copy.deepcopy(source)
        result = pick_vertices(source, viewport(), [100, 100], [49.5, 49.5], max_hits=1)
        self.assertEqual(result["total_hits"], 2)
        self.assertTrue(result["ambiguous"])
        self.assertTrue(result["truncated"])
        self.assertEqual(result["candidates"][0]["point_index"], 1)
        full = pick_vertices(source, viewport(), [100, 100], [49.5, 49.5])
        self.assertEqual([p["point_index"] for p in full["candidates"]], [1, 0])
        self.assertEqual(source, untouched)

    def test_axis_drag_projects_pointer_and_reports_residual(self):
        result = drag_vertex(rows(), viewport(), [100, 100],
            dict(string_id=9, segment_index=0, point_index=0), [69.5, 29.5], constraint="X")
        self.assertEqual(result["after_xyz"], [7., 5., 0.])
        self.assertEqual(result["end_pixel_actual"], [69.5, 49.5])
        self.assertAlmostEqual(result["screen_residual_pixels"], 20.)

    def test_xy_drag_and_view_plane_have_known_exact_destination(self):
        for constraint in ("XY", "VIEW_PLANE"):
            result = drag_vertex(rows(), viewport(), [100, 100],
                dict(string_id=9, segment_index=0, point_index=1), [69.5, 29.5], constraint=constraint)
            self.assertEqual(result["after_xyz"], [7., 7., 1.])

    def test_edge_on_axis_and_planes_require_another_view(self):
        for constraint in ("Z", "XZ", "YZ"):
            with self.subTest(constraint=constraint), self.assertRaisesRegex(ValueError, "edge-on"):
                drag_vertex(rows(), viewport(), [100, 100],
                    dict(string_id=9, segment_index=0, point_index=0), [69.5, 29.5], constraint=constraint)

    def test_oblique_xy_projection_preserves_z_and_reaches_requested_pixel(self):
        # A 45-degree view about X; the image's vertical unit is (0,cos,sin).
        c = math.sqrt(.5)
        view = viewport()
        frame = view["camera_before"]
        frame.update(camera=[5., 5. - 10*c, 10*c], target=[5., 5., 0.])
        frame["framing"].update(bottom=[5., 5.-5*c, -5*c], top=[5., 5.+5*c, 5*c])
        view["camera_after"] = copy.deepcopy(frame)
        result = drag_vertex(rows(), view, [100, 100],
            dict(string_id=9, segment_index=0, point_index=0), [69.5, 29.5], constraint="XY")
        self.assertAlmostEqual(result["after_xyz"][0], 7.)
        self.assertAlmostEqual(result["after_xyz"][1], 5. + 2/c)
        self.assertEqual(result["after_xyz"][2], 0.)
        self.assertLess(result["screen_residual_pixels"], 1e-10)
        moved = copy.deepcopy(rows())
        moved[0].update(dict(zip("xyz", result["after_xyz"])))
        query = pick_vertices(moved, view, [100, 100], [69.5, 29.5], tolerance_pixels=.01)
        self.assertEqual(query["candidates"][0]["point_index"], 0)

    def test_duplicate_identity_is_not_silently_resolved(self):
        source = rows()
        source[1]["point_index"] = 0
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            drag_vertex(source, viewport(), [100, 100],
                dict(string_id=9, segment_index=0, point_index=0), [60., 60.])

    def test_invalid_numbers_capture_pixels_and_identities_are_rejected(self):
        identity = dict(string_id=9, segment_index=0, point_index=0)
        for pixel in ([math.nan, 50.], [True, 50.], [100., 50.], [-1., 50.]):
            with self.subTest(pixel=pixel), self.assertRaises(ValueError):
                pick_vertices(rows(), viewport(), [100, 100], pixel)
        with self.assertRaises(ValueError):
            drag_vertex(rows(), viewport(), [100, 100], dict(identity, point_index=True), [60., 60.])
        with self.assertRaisesRegex(ValueError, "zero"):
            drag_vertex(rows(), viewport(), [100, 100], identity, [49.5, 49.5])
        changed = viewport()
        changed["camera_after"]["camera"][0] += 1
        with self.assertRaisesRegex(ValueError, "camera"):
            pick_vertices(rows(), changed, [100, 100], [49.5, 49.5])


if __name__ == "__main__":
    unittest.main()
