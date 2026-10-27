import copy
import math
import sys
from pathlib import Path
import unittest

# Ensure src is in sys.path
src_path = Path(__file__).resolve().parent.parent / "src"
if str(src_path) not in sys.path:
    sys.path.insert(0, str(src_path))

from surpac_bridge.surface import validate_surface_input, verify_surface


def make_point(string_id: int, segment_index: int, point_index: int, x: float, y: float, z: float, **kwargs):
    row = {
        "string_id": string_id,
        "segment_index": segment_index,
        "point_index": point_index,
        "x": float(x),
        "y": float(y),
        "z": float(z),
        "d1": kwargs.get("d1", ""),
        "d2": kwargs.get("d2", ""),
        "d3": kwargs.get("d3", "")
    }
    for k, v in kwargs.items():
        if k not in row:
            row[k] = v
    return row


class TestSurfaceMath(unittest.TestCase):

    def setUp(self):
        # Standard 10x10 square plane at Z = 10.0
        self.square_rows = [
            make_point(1, 0, 0, 0.0, 0.0, 10.0),
            make_point(1, 0, 1, 10.0, 0.0, 10.0),
            make_point(1, 0, 2, 10.0, 10.0, 10.0),
            make_point(1, 0, 3, 0.0, 10.0, 10.0),
        ]
        # Two triangles covering the 10x10 square
        self.square_triangles = [
            (1, 1, 1, 0.0, 0.0, 10.0, 10.0, 0.0, 10.0, 10.0, 10.0, 10.0),
            (1, 1, 2, 0.0, 0.0, 10.0, 10.0, 10.0, 10.0, 0.0, 10.0, 10.0),
        ]

    def test_validate_input_plane_square_known_area(self):
        res = validate_surface_input(self.square_rows, breaklines=False, tolerance_m=0.001)
        self.assertTrue(res["input_validated"])
        self.assertEqual(res["point_count"], 4)
        self.assertEqual(res["unique_xy_count"], 4)
        self.assertAlmostEqual(res["convex_hull_area_m2"], 100.0, places=3)
        self.assertAlmostEqual(res["plan_area_m2"], 100.0, places=3)

    def test_validate_input_collinear_rejected(self):
        rows = [
            make_point(1, 0, 0, 0.0, 0.0, 5.0),
            make_point(1, 0, 1, 5.0, 5.0, 5.0),
            make_point(1, 0, 2, 10.0, 10.0, 5.0),
        ]
        with self.assertRaises(ValueError) as ctx:
            validate_surface_input(rows, breaklines=False, tolerance_m=0.001)
        self.assertIn("collinear", str(ctx.exception).lower())

    def test_validate_input_fewer_than_three_points(self):
        rows = [
            make_point(1, 0, 0, 0.0, 0.0, 5.0),
            make_point(1, 0, 1, 10.0, 10.0, 5.0),
        ]
        with self.assertRaises(ValueError):
            validate_surface_input(rows, breaklines=False, tolerance_m=0.001)

    def test_validate_input_conflicting_xy_distinct_z(self):
        rows = [
            make_point(1, 0, 0, 0.0, 0.0, 5.0),
            make_point(1, 0, 1, 10.0, 0.0, 5.0),
            make_point(1, 0, 2, 0.0, 10.0, 5.0),
            make_point(1, 0, 3, 0.0, 0.0, 25.0),  # Duplicate XY, distinct Z
        ]
        with self.assertRaises(ValueError) as ctx:
            validate_surface_input(rows, breaklines=False, tolerance_m=0.001)
        self.assertIn("distinct z", str(ctx.exception).lower())

    def test_validate_input_too_close_unequal_xy(self):
        rows = [
            make_point(1, 0, 0, 0.0, 0.0, 5.0),
            make_point(1, 0, 1, 10.0, 0.0, 5.0),
            make_point(1, 0, 2, 0.0, 10.0, 5.0),
            make_point(1, 0, 3, 0.0, 0.0004, 5.0),  # Distance 0.0004 < tolerance 0.001
        ]
        with self.assertRaises(ValueError) as ctx:
            validate_surface_input(rows, breaklines=False, tolerance_m=0.001)
        self.assertIn("too close", str(ctx.exception).lower())

    def test_validate_input_exceeds_max_vertices(self):
        rows = [make_point(1, 0, i, float(i % 100), float(i // 100), 5.0) for i in range(5001)]
        with self.assertRaises(ValueError) as ctx:
            validate_surface_input(rows, breaklines=False, tolerance_m=0.001)
        self.assertIn("5000", str(ctx.exception))

    def test_validate_input_crossing_breaklines(self):
        # Two segments that cross in the middle
        rows = [
            make_point(1, 0, 0, 0.0, 0.0, 5.0),
            make_point(1, 0, 1, 10.0, 10.0, 5.0),
            make_point(2, 0, 0, 0.0, 10.0, 5.0),
            make_point(2, 0, 1, 10.0, 0.0, 5.0),
        ]
        with self.assertRaises(ValueError) as ctx:
            validate_surface_input(rows, breaklines=True, tolerance_m=0.001)
        self.assertIn("cross", str(ctx.exception).lower())

    def test_validate_input_t_intersection_breaklines(self):
        # Edge 1 from (0,0) to (10,0). Edge 2 from (5,5) ending at (5,0)
        rows = [
            make_point(1, 0, 0, 0.0, 0.0, 5.0),
            make_point(1, 0, 1, 10.0, 0.0, 5.0),
            make_point(2, 0, 0, 5.0, 5.0, 5.0),
            make_point(2, 0, 1, 5.0, 0.0, 5.0),
            make_point(3, 0, 0, 0.0, 10.0, 5.0),  # noncollinear helper
        ]
        with self.assertRaises(ValueError) as ctx:
            validate_surface_input(rows, breaklines=True, tolerance_m=0.001)
        self.assertIn("t-intersection", str(ctx.exception).lower())

    def test_validate_input_shared_endpoints_allowed(self):
        # Connected boundary closure
        rows = [
            make_point(1, 0, 0, 0.0, 0.0, 5.0),
            make_point(1, 0, 1, 10.0, 0.0, 5.0),
            make_point(1, 0, 2, 10.0, 10.0, 5.0),
            make_point(1, 0, 3, 0.0, 10.0, 5.0),
            make_point(1, 0, 4, 0.0, 0.0, 5.0),  # Closes on start
        ]
        res = validate_surface_input(rows, breaklines=True, tolerance_m=0.001)
        self.assertTrue(res["input_validated"])
        self.assertEqual(res["unique_xy_count"], 4)

    def test_verify_surface_plane_square_success(self):
        res = verify_surface(self.square_rows, self.square_triangles, breaklines=False, tolerance_m=0.001)
        self.assertTrue(res["surface_verified"])
        self.assertEqual(res["mesh_triangle_count"], 2)
        self.assertAlmostEqual(res["mesh_xy_area_m2"], 100.0, places=3)
        self.assertAlmostEqual(res["plan_area_m2"], 100.0, places=3)
        self.assertAlmostEqual(res["convex_hull_area_m2"], 100.0, places=3)
        self.assertAlmostEqual(res["area_diff_m2"], 0.0, places=4)

    def test_verify_surface_missing_point(self):
        # 4 input points, but mesh only covers 3 (omits (0,10,10))
        triangles = [
            (1, 1, 1, 0.0, 0.0, 10.0, 10.0, 0.0, 10.0, 10.0, 10.0, 10.0)
        ]
        with self.assertRaises(ValueError) as ctx:
            verify_surface(self.square_rows, triangles, breaklines=False, tolerance_m=0.001)
        err = str(ctx.exception).lower()
        self.assertTrue("missing" in err or "coverage" in err or "point" in err)

    def test_verify_surface_unexpected_extra_vertex(self):
        # Mesh introduces an invented vertex at (5, 5, 10) not present in input
        triangles = [
            (1, 1, 1, 0.0, 0.0, 10.0, 10.0, 0.0, 10.0, 5.0, 5.0, 10.0),
            (1, 1, 2, 10.0, 0.0, 10.0, 10.0, 10.0, 10.0, 5.0, 5.0, 10.0),
            (1, 1, 3, 10.0, 10.0, 10.0, 0.0, 10.0, 10.0, 5.0, 5.0, 10.0),
            (1, 1, 4, 0.0, 10.0, 10.0, 0.0, 0.0, 10.0, 5.0, 5.0, 10.0),
        ]
        with self.assertRaises(ValueError) as ctx:
            verify_surface(self.square_rows, triangles, breaklines=False, tolerance_m=0.001)
        self.assertIn("unexpected vertex", str(ctx.exception).lower())

    def test_verify_surface_missing_breakline(self):
        # Input has a breakline from (0,0) to (10,10)
        rows = [
            make_point(1, 0, 0, 0.0, 0.0, 10.0),
            make_point(1, 0, 1, 10.0, 10.0, 10.0),  # Breakline across diagonal
            make_point(2, 0, 0, 10.0, 0.0, 10.0),
            make_point(2, 0, 1, 0.0, 10.0, 10.0),
        ]
        # Mesh triangulated with opposite diagonal (10,0)-(0,10)
        triangles = [
            (1, 1, 1, 0.0, 0.0, 10.0, 10.0, 0.0, 10.0, 0.0, 10.0, 10.0),
            (1, 1, 2, 10.0, 0.0, 10.0, 10.0, 10.0, 10.0, 0.0, 10.0, 10.0),
        ]
        with self.assertRaises(ValueError) as ctx:
            verify_surface(rows, triangles, breaklines=True, tolerance_m=0.001)
        self.assertIn("breakline", str(ctx.exception).lower())

    def test_verify_surface_nonfinite_mesh(self):
        triangles = [
            (1, 1, 1, 0.0, 0.0, 10.0, float("nan"), 0.0, 10.0, 10.0, 10.0, 10.0),
            (1, 1, 2, 0.0, 0.0, 10.0, 10.0, 10.0, 10.0, 0.0, 10.0, 10.0),
        ]
        with self.assertRaises(ValueError) as ctx:
            verify_surface(self.square_rows, triangles, breaklines=False, tolerance_m=0.001)
        self.assertIn("non-finite", str(ctx.exception).lower())

    def test_verify_surface_duplicate_triangles(self):
        triangles = [
            (1, 1, 1, 0.0, 0.0, 10.0, 10.0, 0.0, 10.0, 10.0, 10.0, 10.0),
            (1, 1, 2, 0.0, 0.0, 10.0, 10.0, 0.0, 10.0, 10.0, 10.0, 10.0),  # Duplicate
        ]
        with self.assertRaises(ValueError) as ctx:
            verify_surface(self.square_rows, triangles, breaklines=False, tolerance_m=0.001)
        self.assertIn("duplicate", str(ctx.exception).lower())

    def test_verify_surface_overlapping_triangles(self):
        # Mesh triangles overlap, making total area 150 > convex hull 100
        triangles = [
            (1, 1, 1, 0.0, 0.0, 10.0, 10.0, 0.0, 10.0, 10.0, 10.0, 10.0),
            (1, 1, 2, 0.0, 0.0, 10.0, 10.0, 10.0, 10.0, 0.0, 10.0, 10.0),
            (1, 1, 3, 0.0, 0.0, 10.0, 10.0, 0.0, 10.0, 0.0, 10.0, 10.0),  # Overlapping half
        ]
        with self.assertRaises(ValueError) as ctx:
            verify_surface(self.square_rows, triangles, breaklines=False, tolerance_m=0.001)
        self.assertIn("overlap", str(ctx.exception).lower())

    def test_verify_surface_valid_contours(self):
        # Plane where Z = X
        rows = [
            make_point(1, 0, 0, 0.0, 0.0, 0.0),
            make_point(1, 0, 1, 10.0, 0.0, 10.0),
            make_point(1, 0, 2, 10.0, 10.0, 10.0),
            make_point(1, 0, 3, 0.0, 10.0, 0.0),
        ]
        triangles = [
            (1, 1, 1, 0.0, 0.0, 0.0, 10.0, 0.0, 10.0, 10.0, 10.0, 10.0),
            (1, 1, 2, 0.0, 0.0, 0.0, 10.0, 10.0, 10.0, 0.0, 10.0, 0.0),
        ]
        contour_spec = {"min_z": 0.0, "max_z": 10.0, "interval_m": 5.0}
        # Level 5.0 line from (5,0,5) to (5,10,5)
        contour_rows = [
            make_point(10, 0, 0, 5.0, 0.0, 5.0),
            make_point(10, 0, 1, 5.0, 10.0, 5.0),
        ]
        res = verify_surface(rows, triangles, breaklines=False, tolerance_m=0.001,
                             contour_rows=contour_rows, contour_spec=contour_spec)
        self.assertTrue(res["surface_verified"])
        self.assertTrue(res["contours_verified"])
        self.assertEqual(res["contour_status"], "VERIFIED")
        self.assertEqual(res["contour_vertex_count"], 2)

    def test_verify_surface_no_contours_valid(self):
        # Contour spec has levels strictly outside terrain range
        contour_spec = {"min_z": 50.0, "max_z": 100.0, "interval_m": 10.0}
        res = verify_surface(self.square_rows, self.square_triangles, breaklines=False, tolerance_m=0.001,
                             contour_rows=None, contour_spec=contour_spec)
        self.assertTrue(res["surface_verified"])
        self.assertTrue(res["contours_verified"])
        self.assertEqual(res["contour_status"], "NO_CONTOURS")

    def test_verify_surface_missing_expected_contours_refused(self):
        # Plane has Z from 0 to 10, contour_spec asks for interval 5, but contour_rows is None
        rows = [
            make_point(1, 0, 0, 0.0, 0.0, 0.0),
            make_point(1, 0, 1, 10.0, 0.0, 10.0),
            make_point(1, 0, 2, 10.0, 10.0, 10.0),
            make_point(1, 0, 3, 0.0, 10.0, 0.0),
        ]
        triangles = [
            (1, 1, 1, 0.0, 0.0, 0.0, 10.0, 0.0, 10.0, 10.0, 10.0, 10.0),
            (1, 1, 2, 0.0, 0.0, 0.0, 10.0, 10.0, 10.0, 0.0, 10.0, 0.0),
        ]
        contour_spec = {"min_z": 0.0, "max_z": 10.0, "interval_m": 5.0}
        with self.assertRaises(ValueError) as ctx:
            verify_surface(rows, triangles, breaklines=False, tolerance_m=0.001,
                           contour_rows=None, contour_spec=contour_spec)
        self.assertIn("contour", str(ctx.exception).lower())

    def test_verify_surface_contour_off_surface(self):
        rows = [
            make_point(1, 0, 0, 0.0, 0.0, 0.0),
            make_point(1, 0, 1, 10.0, 0.0, 10.0),
            make_point(1, 0, 2, 10.0, 10.0, 10.0),
            make_point(1, 0, 3, 0.0, 10.0, 0.0),
        ]
        triangles = [
            (1, 1, 1, 0.0, 0.0, 0.0, 10.0, 0.0, 10.0, 10.0, 10.0, 10.0),
            (1, 1, 2, 0.0, 0.0, 0.0, 10.0, 10.0, 10.0, 0.0, 10.0, 0.0),
        ]
        contour_spec = {"min_z": 0.0, "max_z": 10.0, "interval_m": 5.0}
        # Point has Z = 5.0 at X = 8.0, but surface has Z = 8.0 at X = 8.0
        contour_rows = [
            make_point(10, 0, 0, 8.0, 0.0, 5.0),
            make_point(10, 0, 1, 8.0, 10.0, 5.0),
        ]
        with self.assertRaises(ValueError) as ctx:
            verify_surface(rows, triangles, breaklines=False, tolerance_m=0.001,
                           contour_rows=contour_rows, contour_spec=contour_spec)
        self.assertIn("elevation", str(ctx.exception).lower())

    def test_verify_surface_contour_cross_boundary(self):
        rows = [
            make_point(1, 0, 0, 0.0, 0.0, 0.0),
            make_point(1, 0, 1, 10.0, 0.0, 10.0),
            make_point(1, 0, 2, 10.0, 10.0, 10.0),
            make_point(1, 0, 3, 0.0, 10.0, 0.0),
        ]
        triangles = [
            (1, 1, 1, 0.0, 0.0, 0.0, 10.0, 0.0, 10.0, 10.0, 10.0, 10.0),
            (1, 1, 2, 0.0, 0.0, 0.0, 10.0, 10.0, 10.0, 0.0, 10.0, 0.0),
        ]
        contour_spec = {"min_z": 0.0, "max_z": 10.0, "interval_m": 5.0}
        # Point is outside the mesh (X = 15.0)
        contour_rows = [
            make_point(10, 0, 0, 15.0, 0.0, 5.0),
            make_point(10, 0, 1, 15.0, 10.0, 5.0),
        ]
        with self.assertRaises(ValueError) as ctx:
            verify_surface(rows, triangles, breaklines=False, tolerance_m=0.001,
                           contour_rows=contour_rows, contour_spec=contour_spec)
        self.assertIn("outside", str(ctx.exception).lower())

    def test_large_project_coordinates_origin_stability(self):
        # Large coordinates typical in mining projects
        base_x = 524000.0
        base_y = 3840000.0
        rows = [
            make_point(1, 0, 0, base_x + 0.0, base_y + 0.0, 1200.0),
            make_point(1, 0, 1, base_x + 50.0, base_y + 0.0, 1200.0),
            make_point(1, 0, 2, base_x + 50.0, base_y + 50.0, 1200.0),
            make_point(1, 0, 3, base_x + 0.0, base_y + 50.0, 1200.0),
        ]
        triangles = [
            (1, 1, 1, base_x + 0.0, base_y + 0.0, 1200.0, base_x + 50.0, base_y + 0.0, 1200.0, base_x + 50.0, base_y + 50.0, 1200.0),
            (1, 1, 2, base_x + 0.0, base_y + 0.0, 1200.0, base_x + 50.0, base_y + 50.0, 1200.0, base_x + 0.0, base_y + 50.0, 1200.0),
        ]
        res = verify_surface(rows, triangles, breaklines=False, tolerance_m=0.001)
        self.assertTrue(res["surface_verified"])
        self.assertAlmostEqual(res["mesh_xy_area_m2"], 2500.0, places=3)
        self.assertAlmostEqual(res["plan_area_m2"], 2500.0, places=3)
        self.assertAlmostEqual(res["convex_hull_area_m2"], 2500.0, places=3)

    def test_input_rows_immutability(self):
        original = copy.deepcopy(self.square_rows)
        validate_surface_input(self.square_rows, breaklines=False, tolerance_m=0.001)
        verify_surface(self.square_rows, self.square_triangles, breaklines=False, tolerance_m=0.001)
        self.assertEqual(self.square_rows, original)

    def test_verify_surface_breakline_collinear_subedges_chain(self):
        # Breakline edge along bottom from (0,0) to (10,0)
        rows = [
            make_point(1, 0, 0, 0.0, 0.0, 10.0),
            make_point(1, 0, 1, 10.0, 0.0, 10.0),  # breakline (0,0) -> (10,0)
            make_point(2, 0, 0, 5.0, 0.0, 10.0),   # intermediate point on the line
            make_point(3, 0, 0, 10.0, 10.0, 10.0),
            make_point(3, 0, 1, 0.0, 10.0, 10.0),
        ]
        # Mesh triangulated using (5,0), so (0,0)->(10,0) is split into (0,0)->(5,0) and (5,0)->(10,0)
        triangles = [
            (1, 1, 1, 0.0, 0.0, 10.0, 5.0, 0.0, 10.0, 0.0, 10.0, 10.0),
            (1, 1, 2, 5.0, 0.0, 10.0, 10.0, 0.0, 10.0, 10.0, 10.0, 10.0),
            (1, 1, 3, 5.0, 0.0, 10.0, 10.0, 10.0, 10.0, 0.0, 10.0, 10.0),
        ]
        res = verify_surface(rows, triangles, breaklines=True, tolerance_m=0.001)
        self.assertTrue(res["surface_verified"])
        self.assertTrue(res["breaklines_verified"])

    def test_verify_surface_non_manifold_mesh(self):
        # Mesh where diagonal (0,0)-(10,10) is shared by 3 triangles
        triangles = [
            (1, 1, 1, 0.0, 0.0, 10.0, 10.0, 0.0, 10.0, 10.0, 10.0, 10.0),
            (1, 1, 2, 0.0, 0.0, 10.0, 10.0, 10.0, 10.0, 0.0, 10.0, 10.0),
            (1, 1, 3, 0.0, 0.0, 10.0, 10.0, 10.0, 10.0, 5.0, 15.0, 10.0),  # 3rd tri on diagonal
        ]
        rows = copy.deepcopy(self.square_rows)
        rows.append(make_point(1, 0, 4, 5.0, 15.0, 10.0))
        with self.assertRaises(ValueError) as ctx:
            verify_surface(rows, triangles, breaklines=False, tolerance_m=0.001)
        self.assertIn("non-manifold", str(ctx.exception).lower())

    def test_validate_input_degenerate_breakline_edge(self):
        rows = [
            make_point(1, 0, 0, 0.0, 0.0, 10.0),
            make_point(1, 0, 1, 0.0, 0.0002, 10.0),  # Length < tol
            make_point(1, 0, 2, 10.0, 10.0, 10.0),
        ]
        with self.assertRaises(ValueError) as ctx:
            validate_surface_input(rows, breaklines=True, tolerance_m=0.001)
        self.assertTrue("degenerate" in str(ctx.exception).lower() or "too close" in str(ctx.exception).lower())


if __name__ == "__main__":
    unittest.main()
