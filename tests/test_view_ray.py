"""View pixels must map to a ray, never to an invented surface position."""
import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from surpac_bridge.view_ray import make_view_ray


def viewport():
    camera = {
        "camera": [5.0, 5.0, 10.0], "target": [5.0, 5.0, 0.0],
        "up_vector": [0.0, 1.0, 0.0], "projection": "orthographic",
        "pixel_size": [100, 100], "view_scale": [1.0, 1.0, 1.0],
        "framing": {"center": [5.0, 5.0, 0.0], "left": [0.0, 5.0, 0.0],
                    "right": [10.0, 5.0, 0.0], "top": [5.0, 10.0, 0.0],
                    "bottom": [5.0, 0.0, 0.0],
                    "coordinate_reference": "SCL_VIEW_TO_WORLD_PLANE",
                    "surface_intersection": False},
    }
    return {"source": "SURPAC_NATIVE_GIF_DUMP", "working_directory_restored": True,
            "camera_before": camera, "camera_after": copy.deepcopy(camera)}


BOUNDS = {"x": [0.0, 10.0], "y": [0.0, 10.0], "z": [-1.0, 1.0]}


class ViewRayTests(unittest.TestCase):
    def test_center_pixel_forms_ray_before_nearest_mesh_bound(self):
        result = make_view_ray(viewport(), [49.5, 49.5], BOUNDS, [100, 100])
        self.assertAlmostEqual(result["origin"][0], 5.0)
        self.assertAlmostEqual(result["origin"][1], 5.0)
        self.assertGreater(result["origin"][2], 1.0)
        self.assertEqual(result["direction"], [0.0, 0.0, -1.0])
        self.assertEqual(result["viewport_coordinates"], [0.0, 0.0])

    def test_image_coordinates_use_top_left_and_pixel_centres(self):
        top_left = make_view_ray(viewport(), [0, 0], BOUNDS, [100, 100])
        bottom_right = make_view_ray(viewport(), [99, 99], BOUNDS, [100, 100])
        self.assertAlmostEqual(top_left["origin"][0], 0.05)
        self.assertAlmostEqual(top_left["origin"][1], 9.95)
        self.assertAlmostEqual(bottom_right["origin"][0], 9.95)
        self.assertAlmostEqual(bottom_right["origin"][1], 0.05)

    def test_mismatched_screenshot_or_changed_camera_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "dimensions"):
            make_view_ray(viewport(), [50, 50], BOUNDS, [99, 100])
        changed = viewport()
        changed["camera_after"]["target"][0] = 6.0
        with self.assertRaisesRegex(ValueError, "camera"):
            make_view_ray(changed, [50, 50], BOUNDS, [100, 100])

    def test_perspective_and_inconsistent_plane_are_not_silently_guessed(self):
        perspective = viewport()
        perspective["camera_before"]["projection"] = "perspective"
        perspective["camera_after"] = copy.deepcopy(perspective["camera_before"])
        with self.assertRaisesRegex(ValueError, "orthographic"):
            make_view_ray(perspective, [50, 50], BOUNDS, [100, 100])
        skewed = viewport()
        skewed["camera_before"]["target"] = [6.0, 5.0, 0.0]
        skewed["camera_after"] = copy.deepcopy(skewed["camera_before"])
        with self.assertRaisesRegex(ValueError, "plane"):
            make_view_ray(skewed, [50, 50], BOUNDS, [100, 100])

    def test_bad_pixels_or_bounds_are_rejected(self):
        for pixel in ([100, 0], [-0.1, 0], [float("nan"), 0], [True, 0]):
            with self.subTest(pixel=pixel), self.assertRaises(ValueError):
                make_view_ray(viewport(), pixel, BOUNDS, [100, 100])
        invalid = copy.deepcopy(BOUNDS)
        invalid["z"] = [2.0, 1.0]
        with self.assertRaises(ValueError):
            make_view_ray(viewport(), [50, 50], invalid, [100, 100])


if __name__ == "__main__":
    unittest.main()
