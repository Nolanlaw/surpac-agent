"""Queries must bind native geometry and pixels to their exact receipts."""
import copy
import hashlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tools"), str(ROOT / "tests")]
from mesh_query_mcp import PixelInput, RayInput, MeasureInput, perform_pixel, perform_ray, measure_xyz
from test_view_ray import viewport


class Sessions:
    def __init__(self, records):
        self.records = records

    def get(self, session_id):
        if session_id != "sp-test":
            raise ValueError("unknown session")
        return self

    def get_command(self, command_id):
        return copy.deepcopy(self.records[command_id])


class MeshQueryTests(unittest.TestCase):
    def test_distance_calculation_preserves_project_units_and_rejects_overflow(self):
        a = [3.252126002105907, 0.0, 9.344178372332543]
        b = [3.2291666666666643, 0.0, 9.375]
        result = measure_xyz(MeasureInput(point_a=a, point_b=b))
        self.assertAlmostEqual(result['distance_project_units'], 0.038433108329707436, places=14)
        self.assertEqual(result['coordinate_reference'], 'SAME_CARTESIAN_PROJECT_UNITS_REQUIRED')
        self.assertEqual(result['axis_orientation'], 'NOT_PROVIDED')
        self.assertNotIn('metres', result)
        with self.assertRaises(ValueError):
            measure_xyz(MeasureInput(point_a=[1e308,0.,0.], point_b=[-1e308,0.,0.]))

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.directory = self.root / "runs" / "surpac-session" / "sp-test"
        mesh = self.directory / "inspect" / "native-triangles.csv"
        mesh.parent.mkdir(parents=True)
        mesh.write_text("object_id,trisolation_id,triangle_id,x0,y0,z0,x1,y1,z1,x2,y2,z2\n"
                        "1,2,3,0,0,0,10,0,0,0,10,0\n", encoding="utf8")
        self.mesh = mesh
        self.mesh_hash = hashlib.sha256(mesh.read_bytes()).hexdigest()
        picture = self.directory / "capture" / "viewport.png"
        picture.parent.mkdir()
        buf = io.BytesIO()
        Image.new("RGB", (100, 100), "white").save(buf, format="PNG")
        picture.write_bytes(buf.getvalue())
        self.picture = picture
        self.picture_hash = hashlib.sha256(picture.read_bytes()).hexdigest()
        self.records = {
            "inspect": {"command_id": "inspect", "session_id": "sp-test", "state": "SUCCEEDED",
                        "intent": {"action": "inspect_mesh_copy"},
                        "inspection": {"session_id": "sp-test", "native_reopen_verified": True,
                                       "triangles_artifact": mesh.relative_to(self.root).as_posix(),
                                       "triangles_sha256": self.mesh_hash}},
            "capture": {"command_id": "capture", "session_id": "sp-test", "state": "SUCCEEDED",
                        "intent": {"action": "capture_view"}, "viewport": viewport(),
                        "image": {"artifact": picture.relative_to(self.root).as_posix(),
                                  "sha256": self.picture_hash}},
        }
        self.sessions = Sessions(self.records)
        self.common = {"session_id": "sp-test", "inspection_command_id": "inspect",
                       "expected_triangles_sha256": self.mesh_hash}

    def test_native_triangle_hit_and_pixel_mapping_do_not_claim_gui_selection(self):
        ray = RayInput(**self.common, origin=[2.0, 2.0, 10.0], direction=[0.0, 0.0, -2.0])
        out = perform_ray(ray, self.root, self.sessions)
        self.assertEqual(out["total_hits"], 1)
        self.assertEqual(out["hits"][0]["triangle_id"], 3)
        self.assertEqual(tuple(out["hits"][0]["hit_xyz"]), (2.0, 2.0, 0.0))
        self.assertEqual(out["identity_semantics"], "SCL_GET_ID_NOT_GRAPHICAL_SELECTION_INDEX")
        self.assertFalse(out["native_gui_selection_changed"])
        self.assertEqual(out["distance_reference"], "RAY_ORIGIN_IN_PROJECT_UNITS")
        pixel = PixelInput(**self.common, capture_command_id="capture",
                           expected_image_sha256=self.picture_hash, pixel=[19.5, 79.5])
        out = perform_pixel(pixel, self.root, self.sessions)
        self.assertEqual(out["total_hits"], 1)
        for actual, expected in zip(out["hits"][0]["hit_xyz"], [2.0, 2.0, 0.0]):
            self.assertAlmostEqual(actual, expected, places=8)
        self.assertFalse(out["native_gui_selection_changed"])
        self.assertEqual(out["ray"]["origin_reference"], "BEFORE_MESH_BOUNDS_NOT_CAMERA")

    def test_changed_mesh_or_wrong_receipt_is_rejected(self):
        params = RayInput(**self.common, origin=[2.0, 2.0, 10.0], direction=[0.0, 0.0, -1.0])
        self.mesh.write_text("modified", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "(?i)(hash|sha|changed)"):
            perform_ray(params, self.root, self.sessions)
        self.records["inspect"]["inspection"].pop("triangles_sha256")
        with self.assertRaisesRegex(ValueError, "(?i)(digest|sha|inspect)"):
            perform_ray(params, self.root, self.sessions)

    def test_capture_must_be_same_session_and_image_bytes_unchanged(self):
        params = PixelInput(**self.common, capture_command_id="capture",
                            expected_image_sha256=self.picture_hash, pixel=[19.5, 79.5])
        self.records["capture"]["session_id"] = "some-other-session"
        with self.assertRaisesRegex(ValueError, "(?i)(session|receipt)"):
            perform_pixel(params, self.root, self.sessions)
        self.records["capture"]["session_id"] = "sp-test"
        self.picture.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            perform_pixel(params, self.root, self.sessions)

    def test_receipts_cannot_point_to_another_artifact(self):
        self.records["inspect"]["inspection"]["triangles_artifact"] = "runs/elsewhere.csv"
        params = RayInput(**self.common, origin=[2.0, 2.0, 10.0], direction=[0.0, 0.0, -1.0])
        with self.assertRaisesRegex(ValueError, "(?i)(artifact|path)"):
            perform_ray(params, self.root, self.sessions)


if __name__ == "__main__":
    unittest.main()
