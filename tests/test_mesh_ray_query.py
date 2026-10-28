"""Comprehensive unit test suite for mesh_ray_query module.

Tests cover:
- Exact analytic 3-4-5 distance and hit point calculation
- Two-sided triangle intersections (front-face and back-face)
- Shared edge and vertex ties without arbitrary identity preference
- Multi-layer piercing, distance sorting, and max_hits truncation
- max_distance filtering in native input coordinate units
- Empty meshes, degenerate triangles, and parallel rays
- Numeric stability with large Surpac mining project coordinates
- Direction normalization preserving exact physical Euclidean distance
- Strict validation: zero direction, bools, non-finite floats, invalid limits, malformed rows
- Immutability guarantee for input rows
"""

import copy
import math
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from surpac_bridge.mesh_ray_query import trace_ray_triangles


class TestExactAnalyticHits(unittest.TestCase):
    """Verify exact analytic hit points, distances, and barycentric coordinates."""

    def test_normal_ray_front_face_z5(self):
        # Triangle on z=5 plane: (0,0,5), (10,0,5), (0,10,5)
        # Hand-calculated hit point for ray from (2, 3, 0) along (0, 0, 1):
        # Distance: 5.0
        # Hit point: (2.0, 3.0, 5.0)
        # Barycentric:
        #   w0 * (0,0,5) + w1 * (10,0,5) + w2 * (0,10,5) = (2,3,5)
        #   w1 = 2/10 = 0.2, w2 = 3/10 = 0.3, w0 = 1 - 0.2 - 0.3 = 0.5
        rows = [
            (1, 1, 101, 0.0, 0.0, 5.0, 10.0, 0.0, 5.0, 0.0, 10.0, 5.0),
        ]
        origin = (2.0, 3.0, 0.0)
        direction = (0.0, 0.0, 1.0)

        res = trace_ray_triangles(rows, origin, direction)

        self.assertEqual(res["total_hits"], 1)
        self.assertEqual(res["matched_count"], 1)
        self.assertEqual(res["returned_count"], 1)
        self.assertEqual(len(res["hits"]), 1)

        hit = res["hits"][0]
        self.assertEqual(hit["identity"], (1, 1, 101))
        self.assertEqual(hit["object_id"], 1)
        self.assertEqual(hit["trisolation_id"], 1)
        self.assertEqual(hit["triangle_id"], 101)
        self.assertAlmostEqual(hit["distance"], 5.0, places=9)
        self.assertAlmostEqual(hit["hit_xyz"][0], 2.0, places=9)
        self.assertAlmostEqual(hit["hit_xyz"][1], 3.0, places=9)
        self.assertAlmostEqual(hit["hit_xyz"][2], 5.0, places=9)
        self.assertAlmostEqual(hit["barycentric"][0], 0.5, places=9)
        self.assertAlmostEqual(hit["barycentric"][1], 0.2, places=9)
        self.assertAlmostEqual(hit["barycentric"][2], 0.3, places=9)

    def test_direction_normalization_preserves_physical_distance(self):
        # Direction has magnitude 10.0: (0, 0, 10.0)
        # Physical distance must remain 5.0, not 0.5!
        rows = [
            (1, 1, 101, 0.0, 0.0, 5.0, 10.0, 0.0, 5.0, 0.0, 10.0, 5.0),
        ]
        origin = (2.0, 3.0, 0.0)
        direction = (0.0, 0.0, 10.0)

        res = trace_ray_triangles(rows, origin, direction)
        hit = res["hits"][0]
        self.assertAlmostEqual(hit["distance"], 5.0, places=9)
        self.assertAlmostEqual(hit["hit_xyz"][2], 5.0, places=9)

    def test_oblique_ray_3_4_5(self):
        # Triangle on plane x=0: (0,0,0), (0,10,0), (0,0,10)
        # Origin: (3.0, 0.0, 0.0), direction (-3.0, 4.0, 0.0) (magnitude 5.0)
        # Hits x=0 at t=5.0 physical units.
        # Hit point: (0.0, 4.0, 0.0)
        # Barycentric:
        #   w0*(0,0,0) + w1*(0,10,0) + w2*(0,0,10) = (0,4,0)
        #   w1 = 4/10 = 0.4, w2 = 0.0, w0 = 0.6
        rows = [
            (2, 1, 201, 0.0, 0.0, 0.0, 0.0, 10.0, 0.0, 0.0, 0.0, 10.0),
        ]
        origin = (3.0, 0.0, 0.0)
        direction = (-3.0, 4.0, 0.0)

        res = trace_ray_triangles(rows, origin, direction)
        self.assertEqual(res["total_hits"], 1)
        hit = res["hits"][0]
        self.assertAlmostEqual(hit["distance"], 5.0, places=9)
        self.assertAlmostEqual(hit["hit_xyz"][0], 0.0, places=9)
        self.assertAlmostEqual(hit["hit_xyz"][1], 4.0, places=9)
        self.assertAlmostEqual(hit["hit_xyz"][2], 0.0, places=9)
        self.assertAlmostEqual(hit["barycentric"][0], 0.6, places=9)
        self.assertAlmostEqual(hit["barycentric"][1], 0.4, places=9)
        self.assertAlmostEqual(hit["barycentric"][2], 0.0, places=9)

    def test_origin_on_triangle_zero_distance(self):
        # Origin lies directly on the triangle
        rows = [
            (1, 1, 101, 0.0, 0.0, 5.0, 10.0, 0.0, 5.0, 0.0, 10.0, 5.0),
        ]
        origin = (2.0, 3.0, 5.0)
        direction = (0.0, 0.0, 1.0)

        res = trace_ray_triangles(rows, origin, direction)
        self.assertEqual(res["total_hits"], 1)
        hit = res["hits"][0]
        self.assertAlmostEqual(hit["distance"], 0.0, places=9)
        self.assertAlmostEqual(hit["hit_xyz"][0], 2.0, places=9)
        self.assertAlmostEqual(hit["hit_xyz"][1], 3.0, places=9)
        self.assertAlmostEqual(hit["hit_xyz"][2], 5.0, places=9)

    def test_vertex_exact_hits_all_three_vertices(self):
        # Triangle: V0=(0,0,5), V1=(10,0,5), V2=(0,10,5)
        rows = [
            (1, 1, 101, 0.0, 0.0, 5.0, 10.0, 0.0, 5.0, 0.0, 10.0, 5.0),
        ]
        # Hit on V0 (0,0,5)
        res0 = trace_ray_triangles(rows, origin=(0.0, 0.0, 0.0), direction=(0.0, 0.0, 1.0))
        self.assertEqual(res0["total_hits"], 1)
        self.assertAlmostEqual(res0["hits"][0]["barycentric"][0], 1.0, places=9)
        self.assertAlmostEqual(res0["hits"][0]["barycentric"][1], 0.0, places=9)
        self.assertAlmostEqual(res0["hits"][0]["barycentric"][2], 0.0, places=9)

        # Hit on V1 (10,0,5)
        res1 = trace_ray_triangles(rows, origin=(10.0, 0.0, 0.0), direction=(0.0, 0.0, 1.0))
        self.assertEqual(res1["total_hits"], 1)
        self.assertAlmostEqual(res1["hits"][0]["barycentric"][0], 0.0, places=9)
        self.assertAlmostEqual(res1["hits"][0]["barycentric"][1], 1.0, places=9)
        self.assertAlmostEqual(res1["hits"][0]["barycentric"][2], 0.0, places=9)

        # Hit on V2 (0,10,5)
        res2 = trace_ray_triangles(rows, origin=(0.0, 10.0, 0.0), direction=(0.0, 0.0, 1.0))
        self.assertEqual(res2["total_hits"], 1)
        self.assertAlmostEqual(res2["hits"][0]["barycentric"][0], 0.0, places=9)
        self.assertAlmostEqual(res2["hits"][0]["barycentric"][1], 0.0, places=9)
        self.assertAlmostEqual(res2["hits"][0]["barycentric"][2], 1.0, places=9)

    def test_miss_outside_triangle_bounds(self):
        # Triangle: V0=(0,0,5), V1=(10,0,5), V2=(0,10,5)
        rows = [
            (1, 1, 101, 0.0, 0.0, 5.0, 10.0, 0.0, 5.0, 0.0, 10.0, 5.0),
        ]
        # Ray passing through (-0.5, 2.0, 5.0) -> outside u < 0
        res_neg_u = trace_ray_triangles(rows, origin=(-0.5, 2.0, 0.0), direction=(0.0, 0.0, 1.0))
        self.assertEqual(res_neg_u["total_hits"], 0)

        # Ray passing through (2.0, -0.5, 5.0) -> outside v < 0
        res_neg_v = trace_ray_triangles(rows, origin=(2.0, -0.5, 0.0), direction=(0.0, 0.0, 1.0))
        self.assertEqual(res_neg_v["total_hits"], 0)

        # Ray passing through (6.0, 6.0, 5.0) -> outside u + v > 1
        res_outside_diag = trace_ray_triangles(rows, origin=(6.0, 6.0, 0.0), direction=(0.0, 0.0, 1.0))
        self.assertEqual(res_outside_diag["total_hits"], 0)


class TestTwoSidedIntersection(unittest.TestCase):
    """Verify both front-face and back-face triangle intersections work."""

    def test_front_and_back_face_hits(self):
        # Triangle on z=0 with normal +Z: (0,0,0), (10,0,0), (0,10,0)
        rows = [
            (1, 1, 1, 0.0, 0.0, 0.0, 10.0, 0.0, 0.0, 0.0, 10.0, 0.0),
        ]
        # Front face hit (from +Z)
        res_front = trace_ray_triangles(rows, origin=(2.0, 2.0, 10.0), direction=(0.0, 0.0, -1.0))
        self.assertEqual(res_front["total_hits"], 1)
        hit_f = res_front["hits"][0]
        self.assertAlmostEqual(hit_f["distance"], 10.0, places=9)
        self.assertAlmostEqual(hit_f["hit_xyz"][2], 0.0, places=9)
        self.assertAlmostEqual(hit_f["barycentric"][0], 0.6, places=9)
        self.assertAlmostEqual(hit_f["barycentric"][1], 0.2, places=9)
        self.assertAlmostEqual(hit_f["barycentric"][2], 0.2, places=9)

        # Back face hit (from -Z)
        res_back = trace_ray_triangles(rows, origin=(2.0, 2.0, -10.0), direction=(0.0, 0.0, 1.0))
        self.assertEqual(res_back["total_hits"], 1)
        hit_b = res_back["hits"][0]
        self.assertAlmostEqual(hit_b["distance"], 10.0, places=9)
        self.assertAlmostEqual(hit_b["hit_xyz"][2], 0.0, places=9)
        self.assertAlmostEqual(hit_b["barycentric"][0], 0.6, places=9)
        self.assertAlmostEqual(hit_b["barycentric"][1], 0.2, places=9)
        self.assertAlmostEqual(hit_b["barycentric"][2], 0.2, places=9)


class TestMultipleHitsAndOrdering(unittest.TestCase):
    """Verify multi-layer piercing, distance sorting, and truncation limits."""

    def setUp(self):
        # 3 parallel triangular sheets at z=10, 20, 30
        self.rows = [
            (1, 1, 30, 0.0, 0.0, 30.0, 10.0, 0.0, 30.0, 0.0, 10.0, 30.0),
            (1, 1, 10, 0.0, 0.0, 10.0, 10.0, 0.0, 10.0, 0.0, 10.0, 10.0),
            (1, 1, 20, 0.0, 0.0, 20.0, 10.0, 0.0, 20.0, 0.0, 10.0, 20.0),
        ]
        self.origin = (2.0, 2.0, 0.0)
        self.direction = (0.0, 0.0, 1.0)

    def test_piercing_and_distance_sorting(self):
        res = trace_ray_triangles(self.rows, self.origin, self.direction)
        self.assertEqual(res["total_hits"], 3)
        self.assertEqual(res["returned_count"], 3)

        # Sorted strictly ascending by distance: 10.0, 20.0, 30.0
        hits = res["hits"]
        self.assertEqual([h["triangle_id"] for h in hits], [10, 20, 30])
        self.assertAlmostEqual(hits[0]["distance"], 10.0, places=9)
        self.assertAlmostEqual(hits[1]["distance"], 20.0, places=9)
        self.assertAlmostEqual(hits[2]["distance"], 30.0, places=9)

    def test_max_hits_truncation(self):
        # Truncate to first 2 hits
        res = trace_ray_triangles(self.rows, self.origin, self.direction, max_hits=2)
        self.assertEqual(res["total_hits"], 3)  # before truncation!
        self.assertEqual(res["returned_count"], 2)
        self.assertEqual([h["triangle_id"] for h in res["hits"]], [10, 20])

    def test_max_distance_cutoff(self):
        # Only include hits within distance <= 25.0
        res = trace_ray_triangles(self.rows, self.origin, self.direction, max_distance=25.0)
        self.assertEqual(res["total_hits"], 2)
        self.assertEqual(res["returned_count"], 2)
        self.assertEqual([h["triangle_id"] for h in res["hits"]], [10, 20])

    def test_default_max_hits_truncates_at_twenty(self):
        # 25 layers from z=1 to z=25
        many_rows = [
            (1, 1, i, 0.0, 0.0, float(i), 10.0, 0.0, float(i), 0.0, 10.0, float(i))
            for i in range(1, 26)
        ]
        res = trace_ray_triangles(many_rows, origin=(2.0, 2.0, 0.0), direction=(0.0, 0.0, 1.0))
        self.assertEqual(res["total_hits"], 25)
        self.assertEqual(res["returned_count"], 20)
        self.assertEqual(len(res["hits"]), 20)
        # Check first and last returned
        self.assertEqual(res["hits"][0]["triangle_id"], 1)
        self.assertEqual(res["hits"][-1]["triangle_id"], 20)

    def test_generator_input_rows(self):
        # Verify generator/iterator input rows are supported
        def row_generator():
            for i in (10, 20, 30):
                yield (1, 1, i, 0.0, 0.0, float(i), 10.0, 0.0, float(i), 0.0, 10.0, float(i))

        res = trace_ray_triangles(row_generator(), self.origin, self.direction)
        self.assertEqual(res["total_hits"], 3)
        self.assertEqual(res["returned_count"], 3)

    def test_hits_behind_origin_ignored(self):
        # Origin at z=15: layer at z=10 is behind ray direction (+Z)
        res = trace_ray_triangles(self.rows, origin=(2.0, 2.0, 15.0), direction=(0.0, 0.0, 1.0))
        self.assertEqual(res["total_hits"], 2)
        self.assertEqual([h["triangle_id"] for h in res["hits"]], [20, 30])
        self.assertAlmostEqual(res["hits"][0]["distance"], 5.0, places=9)
        self.assertAlmostEqual(res["hits"][1]["distance"], 15.0, places=9)


class TestEdgeAndSharedTriangleTies(unittest.TestCase):
    """Verify shared edges and vertices retain all tied triangle hits."""

    def test_shared_diagonal_edge_tie(self):
        # Two triangles meeting along the line x + y = 10 from (10,0,0) to (0,10,0)
        rows = [
            (1, 1, 1, 0.0, 0.0, 0.0, 10.0, 0.0, 0.0, 0.0, 10.0, 0.0),
            (1, 1, 2, 10.0, 0.0, 0.0, 10.0, 10.0, 0.0, 0.0, 10.0, 0.0),
        ]
        # Ray strikes (5, 5, 0) directly on the shared diagonal edge
        origin = (5.0, 5.0, 10.0)
        direction = (0.0, 0.0, -1.0)

        res = trace_ray_triangles(rows, origin, direction)
        self.assertEqual(res["total_hits"], 2)
        self.assertEqual(res["returned_count"], 2)

        # Both identities preserved, no arbitrary choice
        ids = {h["triangle_id"] for h in res["hits"]}
        self.assertEqual(ids, {1, 2})
        for h in res["hits"]:
            self.assertAlmostEqual(h["distance"], 10.0, places=9)
            self.assertAlmostEqual(h["hit_xyz"][0], 5.0, places=9)
            self.assertAlmostEqual(h["hit_xyz"][1], 5.0, places=9)
            self.assertAlmostEqual(h["hit_xyz"][2], 0.0, places=9)

    def test_shared_vertex_tie_quad(self):
        # 4 triangles sharing vertex at (5, 5, 0)
        rows = [
            (1, 1, 1, 5.0, 5.0, 0.0, 0.0, 5.0, 0.0, 0.0, 0.0, 0.0),
            (1, 1, 2, 5.0, 5.0, 0.0, 5.0, 0.0, 0.0, 0.0, 0.0, 0.0),
            (1, 1, 3, 5.0, 5.0, 0.0, 10.0, 5.0, 0.0, 10.0, 0.0, 0.0),
            (1, 1, 4, 5.0, 5.0, 0.0, 5.0, 10.0, 0.0, 10.0, 10.0, 0.0),
        ]
        origin = (5.0, 5.0, 10.0)
        direction = (0.0, 0.0, -1.0)

        res = trace_ray_triangles(rows, origin, direction)
        self.assertEqual(res["total_hits"], 4)
        self.assertEqual(res["returned_count"], 4)
        self.assertEqual({h["triangle_id"] for h in res["hits"]}, {1, 2, 3, 4})


class TestDegenerateParallelAndEmpty(unittest.TestCase):
    """Verify handling of empty meshes, degenerate geometry, and parallel rays."""

    def test_empty_mesh(self):
        res = trace_ray_triangles([], origin=(0.0, 0.0, 0.0), direction=(1.0, 0.0, 0.0))
        self.assertEqual(res["total_hits"], 0)
        self.assertEqual(res["matched_count"], 0)
        self.assertEqual(res["returned_count"], 0)
        self.assertEqual(res["hits"], [])

    def test_degenerate_coincident_vertices(self):
        # All 3 vertices coincident: zero area
        rows = [
            (1, 1, 1, 5.0, 5.0, 5.0, 5.0, 5.0, 5.0, 5.0, 5.0, 5.0),
        ]
        res = trace_ray_triangles(rows, origin=(5.0, 5.0, 0.0), direction=(0.0, 0.0, 1.0))
        self.assertEqual(res["total_hits"], 0)
        self.assertEqual(res["hits"], [])

    def test_degenerate_collinear_vertices(self):
        # Collinear vertices along line: zero area
        rows = [
            (1, 1, 1, 0.0, 0.0, 0.0, 5.0, 0.0, 0.0, 10.0, 0.0, 0.0),
        ]
        res = trace_ray_triangles(rows, origin=(2.0, 0.0, 5.0), direction=(0.0, 0.0, -1.0))
        self.assertEqual(res["total_hits"], 0)
        self.assertEqual(res["hits"], [])

    def test_parallel_ray_no_intersection(self):
        # Triangle on z=0. Ray parallel to xy plane at z=5
        rows = [
            (1, 1, 1, 0.0, 0.0, 0.0, 10.0, 0.0, 0.0, 0.0, 10.0, 0.0),
        ]
        res = trace_ray_triangles(rows, origin=(2.0, 2.0, 5.0), direction=(1.0, 0.0, 0.0))
        self.assertEqual(res["total_hits"], 0)

    def test_coplanar_in_plane_ray_no_intersection(self):
        # Ray lies completely in the plane of the triangle
        rows = [
            (1, 1, 1, 0.0, 0.0, 0.0, 10.0, 0.0, 0.0, 0.0, 10.0, 0.0),
        ]
        res = trace_ray_triangles(rows, origin=(2.0, 2.0, 0.0), direction=(1.0, 0.0, 0.0))
        self.assertEqual(res["total_hits"], 0)


class TestNumericStability(unittest.TestCase):
    """Verify numeric stability under large project coordinate translations and near-grazing angles."""

    def test_large_project_coordinates_surpac_scale(self):
        # Surpac mining scale coordinates (500,000E, 3,000,000N, 1,500Z)
        x_off, y_off, z_off = 500000.0, 3000000.0, 1500.0
        rows = [
            (
                1, 1, 999,
                x_off + 0.0, y_off + 0.0, z_off + 5.0,
                x_off + 10.0, y_off + 0.0, z_off + 5.0,
                x_off + 0.0, y_off + 10.0, z_off + 5.0,
            ),
        ]
        origin = (x_off + 2.0, y_off + 3.0, z_off + 0.0)
        direction = (0.0, 0.0, 1.0)

        res = trace_ray_triangles(rows, origin, direction)
        self.assertEqual(res["total_hits"], 1)
        hit = res["hits"][0]
        self.assertAlmostEqual(hit["distance"], 5.0, places=8)
        self.assertAlmostEqual(hit["hit_xyz"][0], x_off + 2.0, places=8)
        self.assertAlmostEqual(hit["hit_xyz"][1], y_off + 3.0, places=8)
        self.assertAlmostEqual(hit["hit_xyz"][2], z_off + 5.0, places=8)
        self.assertAlmostEqual(hit["barycentric"][0], 0.5, places=8)
        self.assertAlmostEqual(hit["barycentric"][1], 0.2, places=8)
        self.assertAlmostEqual(hit["barycentric"][2], 0.3, places=8)

    def test_grazing_near_parallel_ray_stable(self):
        # Ray at an extremely shallow angle to the triangle
        rows = [
            (1, 1, 1, 0.0, 0.0, 0.0, 1000.0, 0.0, 0.0, 0.0, 1000.0, 0.0),
        ]
        # Pointing almost in +X, but with tiny -Z component
        origin = (10.0, 10.0, 0.01)
        direction = (1.0, 0.0, -0.001)
        # Expected hit at z=0:
        # t_z: 0.01 - 0.001 * t = 0 => t = 10 units along direction
        # Hit x = 10 + 10 = 20, y = 10, z = 0
        res = trace_ray_triangles(rows, origin, direction)
        self.assertEqual(res["total_hits"], 1)
        hit = res["hits"][0]
        self.assertAlmostEqual(hit["hit_xyz"][0], 20.0, places=5)
        self.assertAlmostEqual(hit["hit_xyz"][1], 10.0, places=5)
        self.assertAlmostEqual(hit["hit_xyz"][2], 0.0, places=5)


class TestValidationAndRejection(unittest.TestCase):
    """Verify strict rejection of invalid directions, types, limits, and malformed rows."""

    def setUp(self):
        self.valid_rows = [
            (1, 1, 1, 0.0, 0.0, 0.0, 10.0, 0.0, 0.0, 0.0, 10.0, 0.0),
        ]
        self.valid_origin = (2.0, 2.0, 10.0)
        self.valid_dir = (0.0, 0.0, -1.0)

    def test_zero_direction_rejected(self):
        with self.assertRaises(ValueError):
            trace_ray_triangles(self.valid_rows, self.valid_origin, (0.0, 0.0, 0.0))

    def test_bool_in_origin_rejected(self):
        with self.assertRaises(TypeError):
            trace_ray_triangles(self.valid_rows, (True, 2.0, 10.0), self.valid_dir)

    def test_bool_in_direction_rejected(self):
        with self.assertRaises(TypeError):
            trace_ray_triangles(self.valid_rows, self.valid_origin, (0.0, False, 1.0))

    def test_bool_in_max_distance_rejected(self):
        with self.assertRaises(TypeError):
            trace_ray_triangles(self.valid_rows, self.valid_origin, self.valid_dir, max_distance=True)

    def test_bool_in_max_hits_rejected(self):
        with self.assertRaises(TypeError):
            trace_ray_triangles(self.valid_rows, self.valid_origin, self.valid_dir, max_hits=True)

    def test_nan_or_inf_in_origin_rejected(self):
        with self.assertRaises(ValueError):
            trace_ray_triangles(self.valid_rows, (float("nan"), 0.0, 0.0), self.valid_dir)
        with self.assertRaises(ValueError):
            trace_ray_triangles(self.valid_rows, (float("inf"), 0.0, 0.0), self.valid_dir)

    def test_nan_or_inf_in_direction_rejected(self):
        with self.assertRaises(ValueError):
            trace_ray_triangles(self.valid_rows, self.valid_origin, (0.0, float("nan"), 1.0))

    def test_negative_max_distance_rejected(self):
        with self.assertRaises(ValueError):
            trace_ray_triangles(self.valid_rows, self.valid_origin, self.valid_dir, max_distance=-1.0)

    def test_invalid_max_hits_rejected(self):
        with self.assertRaises(ValueError):
            trace_ray_triangles(self.valid_rows, self.valid_origin, self.valid_dir, max_hits=0)
        with self.assertRaises(ValueError):
            trace_ray_triangles(self.valid_rows, self.valid_origin, self.valid_dir, max_hits=-5)

    def test_malformed_row_wrong_length_rejected(self):
        # 11 items instead of 12
        bad_rows = [(1, 1, 1, 0.0, 0.0, 0.0, 10.0, 0.0, 0.0, 0.0, 10.0)]
        with self.assertRaises(ValueError):
            trace_ray_triangles(bad_rows, self.valid_origin, self.valid_dir)

    def test_malformed_row_bool_or_invalid_id_rejected(self):
        # bool in object_id
        bad_rows = [(True, 1, 1, 0.0, 0.0, 0.0, 10.0, 0.0, 0.0, 0.0, 10.0, 0.0)]
        with self.assertRaises(TypeError):
            trace_ray_triangles(bad_rows, self.valid_origin, self.valid_dir)

        # float in triangle_id
        bad_rows2 = [(1, 1, 1.5, 0.0, 0.0, 0.0, 10.0, 0.0, 0.0, 0.0, 10.0, 0.0)]
        with self.assertRaises(TypeError):
            trace_ray_triangles(bad_rows2, self.valid_origin, self.valid_dir)

    def test_malformed_row_nan_coordinate_rejected(self):
        bad_rows = [(1, 1, 1, float("nan"), 0.0, 0.0, 10.0, 0.0, 0.0, 0.0, 10.0, 0.0)]
        with self.assertRaises(ValueError):
            trace_ray_triangles(bad_rows, self.valid_origin, self.valid_dir)

    def test_non_iterable_rows_rejected(self):
        with self.assertRaises(TypeError):
            trace_ray_triangles(12345, self.valid_origin, self.valid_dir)

    def test_input_rows_immutability(self):
        rows = [
            [1, 1, 1, 0.0, 0.0, 0.0, 10.0, 0.0, 0.0, 0.0, 10.0, 0.0],
        ]
        original = copy.deepcopy(rows)
        trace_ray_triangles(rows, self.valid_origin, self.valid_dir)
        self.assertEqual(rows, original)


class TestAdditionalPhysicalBounds(unittest.TestCase):
    def test_direction_magnitude_does_not_change_intersection(self):
        rows = [(1, 1, 1, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0)]
        for factor in (1e-100, 1e100, 1e308):
            with self.subTest(factor=factor):
                result = trace_ray_triangles(rows, (0.2, 0.2, 1.0), (0.0, 0.0, -factor))
                self.assertEqual(result["total_hits"], 1)
                self.assertAlmostEqual(result["hits"][0]["distance"], 1.0)

    def test_small_valid_triangle_is_not_treated_as_degenerate(self):
        rows = [(1, 1, 2, 0.0, 0.0, 0.0, 1e-8, 0.0, 0.0, 0.0, 1e-8, 0.0)]
        result = trace_ray_triangles(rows, (2e-9, 2e-9, 1.0), (0.0, 0.0, -1.0))
        self.assertEqual(result["total_hits"], 1)
        self.assertEqual(result["hits"][0]["triangle_id"], 2)

    def test_distance_cutoffs_never_include_a_hit_outside_the_ray(self):
        rows = [(1, 1, 3, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0)]
        self.assertEqual(trace_ray_triangles(rows, (0.2, 0.2, -1e-10), (0.0, 0.0, -1.0))["total_hits"], 0)
        self.assertEqual(trace_ray_triangles(rows, (0.2, 0.2, 1e-10), (0.0, 0.0, -1.0), max_distance=0.0)["total_hits"], 0)

    def test_truncation_at_shared_edge_is_explicit(self):
        rows = [(1, 1, 1, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0),
                (1, 1, 2, 1.0, 0.0, 0.0, 1.0, 1.0, 0.0, 0.0, 1.0, 0.0)]
        result = trace_ray_triangles(rows, (0.5, 0.5, 1.0), (0.0, 0.0, -1.0), max_hits=1)
        self.assertEqual(result["total_hits"], 2)
        self.assertTrue(result["truncated"])
        self.assertTrue(result["cutoff_distance_tie"])


if __name__ == "__main__":
    unittest.main()
