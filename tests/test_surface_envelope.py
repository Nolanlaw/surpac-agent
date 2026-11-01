import copy
import math
import sys
from pathlib import Path
import unittest
import numpy as np

# Set up sys.path for deps and src
repo_root = Path(__file__).resolve().parent.parent
deps_path = repo_root / "runs" / "surface-envelope-implementation" / f"deps-cp{sys.version_info.major}{sys.version_info.minor}"
src_path = repo_root / "src"
if str(deps_path) not in sys.path:
    sys.path.insert(0, str(deps_path))
if str(src_path) not in sys.path:
    sys.path.insert(0, str(src_path))

import shapely
from shapely.geometry import Polygon
from surpac_bridge.surface import _verify_mesh_embedding, _barycentric
from surpac_bridge.surface_envelope import compute_envelope


def _verify_triangles_conforming(triangles_3d, tol=1e-6):
    """Verify output triangles form a conforming mesh using repo's _verify_mesh_embedding."""
    vertices = []
    v_map = {}

    def get_v_idx(p):
        key = (round(p[0] / tol) * tol, round(p[1] / tol) * tol, round(p[2] / tol) * tol)
        if key not in v_map:
            v_map[key] = len(vertices)
            vertices.append((float(p[0]), float(p[1]), float(p[2])))
        return v_map[key]

    edges = {}
    for tri in triangles_3d:
        idxs = [get_v_idx(p) for p in tri]
        for k in range(3):
            e = tuple(sorted((idxs[k], idxs[(k + 1) % 3])))
            edges[e] = edges.get(e, 0) + 1

    _verify_mesh_embedding(vertices, edges, tol)


class TestSurfaceEnvelope(unittest.TestCase):

    def test_01_crossing_planes_expected_100m2_and_ridge_x5(self):
        """Observed failure case: crossing planes A(z=100+x) and B(z=110-x) on [0,10]x[0,10].
        Area must be exactly 100m2 and ridge at x=5 with z=105.0.
        """
        tri_a = np.array([
            [[0.0, 0.0, 100.0], [10.0, 0.0, 110.0], [10.0, 10.0, 110.0]],
            [[0.0, 0.0, 100.0], [10.0, 10.0, 110.0], [0.0, 10.0, 100.0]]
        ], dtype=float)

        tri_b = np.array([
            [[0.0, 0.0, 110.0], [10.0, 0.0, 100.0], [0.0, 10.0, 110.0]],
            [[10.0, 0.0, 100.0], [10.0, 10.0, 100.0], [0.0, 10.0, 110.0]]
        ], dtype=float)

        res = compute_envelope(tri_a, tri_b, operation='lower')
        self.assertEqual(res['coverage'], 'intersection')
        triangles = res['triangles']
        contributors = res['contributors']
        self.assertEqual(len(triangles), len(contributors))

        # Area check: exactly 100 m^2
        total_area = sum(Polygon([(p[0], p[1]) for p in t]).area for t in triangles)
        self.assertAlmostEqual(total_area, 100.0, places=6)

        # Conforming mesh check
        _verify_triangles_conforming(triangles)

        # Ridge check: points at x=5 must have z=105.0
        ridge_pts = [p for t in triangles for p in t if abs(p[0] - 5.0) < 1e-6]
        self.assertGreater(len(ridge_pts), 0)
        for p in ridge_pts:
            self.assertAlmostEqual(p[2], 105.0, places=6)

        # No vertex in lower envelope may exceed max min(zA, zB) = 105.0
        for t in triangles:
            for p in t:
                za = 100.0 + p[0]
                zb = 110.0 - p[0]
                expected_z = min(za, zb)
                self.assertAlmostEqual(p[2], expected_z, places=6)
                self.assertLessEqual(p[2], 105.0 + 1e-6)

        # Check contributors
        for t, c in zip(triangles, contributors):
            cx = sum(p[0] for p in t) / 3.0
            if cx < 5.0 - 1e-5:
                self.assertEqual(c['source'], 'a')
            elif cx > 5.0 + 1e-5:
                self.assertEqual(c['source'], 'b')

    def test_02_unequal_triangulations_plus_t_junction_candidate(self):
        """Unequal triangulations with candidate T-junction node along shared edge."""
        # Surface A: 2 triangles across y in [-1, 2], x in [0, 2]
        tri_a = np.array([
            [[0.0, 0.0, 10.0], [2.0, 0.0, 10.0], [0.0, 2.0, 10.0]],
            [[0.0, 0.0, 10.0], [2.0, 0.0, 10.0], [1.0, -1.0, 10.0]]
        ], dtype=float)
        # Surface B: 3 triangles with node (1, 0) in y > 0
        tri_b = np.array([
            [[0.0, 0.0, 12.0], [1.0, 0.0, 12.0], [0.0, 2.0, 12.0]],
            [[1.0, 0.0, 12.0], [2.0, 0.0, 12.0], [0.0, 2.0, 12.0]],
            [[0.0, 0.0, 12.0], [2.0, 0.0, 12.0], [1.0, -1.0, 12.0]]
        ], dtype=float)

        res = compute_envelope(tri_a, tri_b, operation='lower')
        self.assertEqual(res['coverage'], 'intersection')
        triangles = res['triangles']

        total_area = sum(Polygon([(p[0], p[1]) for p in t]).area for t in triangles)
        self.assertAlmostEqual(total_area, 3.0, places=6)
        # Conforming check ensures no T-junctions along (0,0)-(2,0)
        _verify_triangles_conforming(triangles)

    def test_03_upper_counterpart(self):
        """Upper envelope of crossing planes A(z=100+x) and B(z=110-x)."""
        tri_a = np.array([
            [[0.0, 0.0, 100.0], [10.0, 0.0, 110.0], [10.0, 10.0, 110.0]],
            [[0.0, 0.0, 100.0], [10.0, 10.0, 110.0], [0.0, 10.0, 100.0]]
        ], dtype=float)

        tri_b = np.array([
            [[0.0, 0.0, 110.0], [10.0, 0.0, 100.0], [0.0, 10.0, 110.0]],
            [[10.0, 0.0, 100.0], [10.0, 10.0, 100.0], [0.0, 10.0, 110.0]]
        ], dtype=float)

        res = compute_envelope(tri_a, tri_b, operation='upper')
        triangles = res['triangles']
        contributors = res['contributors']

        total_area = sum(Polygon([(p[0], p[1]) for p in t]).area for t in triangles)
        self.assertAlmostEqual(total_area, 100.0, places=6)
        _verify_triangles_conforming(triangles)

        # In upper envelope, valley at x=5 has z=105.0; min z is 105.0
        for t in triangles:
            for p in t:
                expected_z = max(100.0 + p[0], 110.0 - p[0])
                self.assertAlmostEqual(p[2], expected_z, places=6)
                self.assertGreaterEqual(p[2], 105.0 - 1e-6)

        # Check contributors: for x < 5, B is upper; for x > 5, A is upper
        for t, c in zip(triangles, contributors):
            cx = sum(p[0] for p in t) / 3.0
            if cx < 5.0 - 1e-5:
                self.assertEqual(c['source'], 'b')
            elif cx > 5.0 + 1e-5:
                self.assertEqual(c['source'], 'a')

    def test_04_translated_utm(self):
        """Translated large UTM coordinates preserve precision and correct ridge/area."""
        ox, oy = 500000.0, 7000000.0
        tri_a = np.array([
            [[ox + 0.0, oy + 0.0, 100.0], [ox + 10.0, oy + 0.0, 110.0], [ox + 10.0, oy + 10.0, 110.0]],
            [[ox + 0.0, oy + 0.0, 100.0], [ox + 10.0, oy + 10.0, 110.0], [ox + 0.0, oy + 10.0, 100.0]]
        ], dtype=float)

        tri_b = np.array([
            [[ox + 0.0, oy + 0.0, 110.0], [ox + 10.0, oy + 0.0, 100.0], [ox + 0.0, oy + 10.0, 110.0]],
            [[ox + 10.0, oy + 0.0, 100.0], [ox + 10.0, oy + 10.0, 100.0], [ox + 0.0, oy + 10.0, 110.0]]
        ], dtype=float)

        res = compute_envelope(tri_a, tri_b, operation='lower')
        triangles = res['triangles']
        total_area = sum(Polygon([(p[0], p[1]) for p in t]).area for t in triangles)
        self.assertAlmostEqual(total_area, 100.0, places=5)

        # All vertices stay in translated coordinates
        for t in triangles:
            for p in t:
                self.assertGreaterEqual(p[0], ox - 1e-5)
                self.assertLessEqual(p[0], ox + 10.0 + 1e-5)
                self.assertGreaterEqual(p[1], oy - 1e-5)
                self.assertLessEqual(p[1], oy + 10.0 + 1e-5)
                expected_z = min(100.0 + (p[0] - ox), 110.0 - (p[0] - ox))
                self.assertAlmostEqual(p[2], expected_z, places=5)

    def test_05_piecewise_nonlinear_tin_barycentric_min_dense_samples(self):
        """Piecewise nonlinear TIN compared against independent barycentric min samples."""
        # 4x4 quad grid = 32 triangles
        nx, ny = 4, 4
        xs = np.linspace(0, 20, nx + 1)
        ys = np.linspace(0, 20, ny + 1)

        tris_a = []
        tris_b = []
        for i in range(nx):
            for j in range(ny):
                x0, x1 = xs[i], xs[i + 1]
                y0, y1 = ys[j], ys[j + 1]
                # Function A: dome-like
                za00 = 50.0 + 0.5 * x0 + 0.3 * y0
                za10 = 50.0 + 0.5 * x1 + 0.3 * y0
                za11 = 50.0 + 0.5 * x1 + 0.3 * y1
                za01 = 50.0 + 0.5 * x0 + 0.3 * y1
                tris_a.append([[x0, y0, za00], [x1, y0, za10], [x1, y1, za11]])
                tris_a.append([[x0, y0, za00], [x1, y1, za11], [x0, y1, za01]])

                # Function B: saddle-like
                zb00 = 60.0 - 0.4 * x0 + 0.6 * y0
                zb10 = 60.0 - 0.4 * x1 + 0.6 * y0
                zb11 = 60.0 - 0.4 * x1 + 0.6 * y1
                zb01 = 60.0 - 0.4 * x0 + 0.6 * y1
                tris_b.append([[x0, y0, zb00], [x1, y0, zb10], [x0, y1, zb01]])
                tris_b.append([[x1, y0, zb10], [x1, y1, zb11], [x0, y1, zb01]])

        tri_a = np.array(tris_a, dtype=float)
        tri_b = np.array(tris_b, dtype=float)

        res = compute_envelope(tri_a, tri_b, operation='lower')
        triangles = res['triangles']
        self.assertGreater(len(triangles), 0)
        _verify_triangles_conforming(triangles)

        # Sample 200 random points inside [1, 19] x [1, 19]
        rng = np.random.default_rng(42)
        sample_x = rng.uniform(1.0, 19.0, 200)
        sample_y = rng.uniform(1.0, 19.0, 200)

        for sx, sy in zip(sample_x, sample_y):
            # Interpolate z_a
            za = None
            for t in tri_a:
                bc = _barycentric((sx, sy), (t[0, 0], t[0, 1]), (t[1, 0], t[1, 1]), (t[2, 0], t[2, 1]))
                if bc is not None and min(bc) >= -1e-9:
                    za = bc[0] * t[0, 2] + bc[1] * t[1, 2] + bc[2] * t[2, 2]
                    break
            zb = None
            for t in tri_b:
                bc = _barycentric((sx, sy), (t[0, 0], t[0, 1]), (t[1, 0], t[1, 1]), (t[2, 0], t[2, 1]))
                if bc is not None and min(bc) >= -1e-9:
                    zb = bc[0] * t[0, 2] + bc[1] * t[1, 2] + bc[2] * t[2, 2]
                    break
            self.assertIsNotNone(za)
            self.assertIsNotNone(zb)
            expected_z = min(za, zb)

            z_env = None
            for t in triangles:
                bc = _barycentric((sx, sy), (t[0][0], t[0][1]), (t[1][0], t[1][1]), (t[2][0], t[2][1]))
                if bc is not None and min(bc) >= -1e-9:
                    z_env = bc[0] * t[0][2] + bc[1] * t[1][2] + bc[2] * t[2][2]
                    break
            self.assertIsNotNone(z_env)
            self.assertAlmostEqual(z_env, expected_z, places=5)

    def test_06_partially_overlapping_domains(self):
        """Envelope computed strictly over footprint intersection without extrapolation."""
        # Surface A: [0, 10] x [0, 10]
        tri_a = np.array([
            [[0.0, 0.0, 10.0], [10.0, 0.0, 10.0], [10.0, 10.0, 10.0]],
            [[0.0, 0.0, 10.0], [10.0, 10.0, 10.0], [0.0, 10.0, 10.0]]
        ], dtype=float)
        # Surface B: [5, 15] x [0, 10]
        tri_b = np.array([
            [[5.0, 0.0, 20.0], [15.0, 0.0, 20.0], [15.0, 10.0, 20.0]],
            [[5.0, 0.0, 20.0], [15.0, 10.0, 20.0], [5.0, 10.0, 20.0]]
        ], dtype=float)

        res = compute_envelope(tri_a, tri_b, operation='lower')
        triangles = res['triangles']
        total_area = sum(Polygon([(p[0], p[1]) for p in t]).area for t in triangles)
        # Intersection footprint is [5, 10] x [0, 10] -> area 50.0
        self.assertAlmostEqual(total_area, 50.0, places=6)
        for t in triangles:
            for p in t:
                self.assertGreaterEqual(p[0], 5.0 - 1e-6)
                self.assertLessEqual(p[0], 10.0 + 1e-6)
                self.assertGreaterEqual(p[1], 0.0 - 1e-6)
                self.assertLessEqual(p[1], 10.0 + 1e-6)
                self.assertAlmostEqual(p[2], 10.0, places=6)

    def test_07_hole_and_disconnected_domains(self):
        """TIN with interior hole and disconnected components preserves holes without bridging."""
        # Surface A: 4 triangles surrounding hole [4, 6] x [4, 6]
        tri_a = np.array([
            [[0.0, 0.0, 5.0], [10.0, 0.0, 5.0], [6.0, 4.0, 5.0]],
            [[0.0, 0.0, 5.0], [6.0, 4.0, 5.0], [4.0, 4.0, 5.0]],
            [[10.0, 0.0, 5.0], [10.0, 10.0, 5.0], [6.0, 6.0, 5.0]],
            [[10.0, 0.0, 5.0], [6.0, 6.0, 5.0], [6.0, 4.0, 5.0]],
            [[10.0, 10.0, 5.0], [0.0, 10.0, 5.0], [4.0, 6.0, 5.0]],
            [[10.0, 10.0, 5.0], [4.0, 6.0, 5.0], [6.0, 6.0, 5.0]],
            [[0.0, 10.0, 5.0], [0.0, 0.0, 5.0], [4.0, 4.0, 5.0]],
            [[0.0, 10.0, 5.0], [4.0, 4.0, 5.0], [4.0, 6.0, 5.0]],
        ], dtype=float)

        # Surface B: solid square [0, 10] x [0, 10]
        tri_b = np.array([
            [[0.0, 0.0, 15.0], [10.0, 0.0, 15.0], [10.0, 10.0, 15.0]],
            [[0.0, 0.0, 15.0], [10.0, 10.0, 15.0], [0.0, 10.0, 15.0]]
        ], dtype=float)

        res = compute_envelope(tri_a, tri_b, operation='lower')
        triangles = res['triangles']
        total_area = sum(Polygon([(p[0], p[1]) for p in t]).area for t in triangles)
        self.assertAlmostEqual(total_area, 96.0, places=6)

        # Hole check: no triangle centroid falls inside hole (4, 6) x (4, 6)
        for t in triangles:
            cx = sum(p[0] for p in t) / 3.0
            cy = sum(p[1] for p in t) / 3.0
            self.assertFalse(4.01 < cx < 5.99 and 4.01 < cy < 5.99)

    def test_08_disjoint_domain_explicit_empty(self):
        """Disjoint domains return explicit EMPTY structure."""
        tri_a = np.array([
            [[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]
        ], dtype=float)
        tri_b = np.array([
            [[10.0, 10.0, 0.0], [11.0, 10.0, 0.0], [10.0, 11.0, 0.0]]
        ], dtype=float)

        res = compute_envelope(tri_a, tri_b, operation='lower')
        self.assertEqual(res['coverage'], 'intersection')
        self.assertEqual(res['triangles'], [])
        self.assertEqual(res['contributors'], [])
        self.assertTrue(res['checks']['empty'])

    def test_09_identical_and_coplanar_surfaces(self):
        """Identical or coplanar surfaces choose deterministic contributor without duplicates."""
        tri_a = np.array([
            [[0.0, 0.0, 20.0], [10.0, 0.0, 20.0], [10.0, 10.0, 20.0]],
            [[0.0, 0.0, 20.0], [10.0, 10.0, 20.0], [0.0, 10.0, 20.0]]
        ], dtype=float)
        tri_b = np.array([
            [[0.0, 0.0, 20.0], [10.0, 0.0, 20.0], [0.0, 10.0, 20.0]],
            [[10.0, 0.0, 20.0], [10.0, 10.0, 20.0], [0.0, 10.0, 20.0]]
        ], dtype=float)

        res = compute_envelope(tri_a, tri_b, operation='lower')
        triangles = res['triangles']
        total_area = sum(Polygon([(p[0], p[1]) for p in t]).area for t in triangles)
        self.assertAlmostEqual(total_area, 100.0, places=6)
        # All contributors deterministically 'a'
        for c in res['contributors']:
            self.assertEqual(c['source'], 'a')

    def test_10_invalid_inputs_nan_vertical_self_overlap_nonmonotone(self):
        """Invalid geometries (NaN, vertical, degenerate, self-overlap) raise ValueError."""
        valid = np.array([[[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]])

        # NaN input
        nan_tri = np.array([[[np.nan, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]])
        with self.assertRaises(ValueError):
            compute_envelope(nan_tri, valid)

        # Vertical triangle
        vert_tri = np.array([[[0.0, 0.0, 0.0], [0.0, 0.0, 5.0], [0.0, 1.0, 0.0]]])
        with self.assertRaises(ValueError):
            compute_envelope(vert_tri, valid)

        # Collinear / degenerate triangle (area == 0)
        degen_tri = np.array([[[0.0, 0.0, 0.0], [1.0, 1.0, 0.0], [2.0, 2.0, 0.0]]])
        with self.assertRaises(ValueError):
            compute_envelope(degen_tri, valid)

        # Self-overlapping faces within one TIN (not XY-monotone)
        overlap_tin = np.array([
            [[0.0, 0.0, 0.0], [2.0, 0.0, 0.0], [0.0, 2.0, 0.0]],
            [[0.5, 0.5, 5.0], [2.5, 0.5, 5.0], [0.5, 2.5, 5.0]]
        ])
        with self.assertRaises(ValueError):
            compute_envelope(overlap_tin, valid)

        # Invalid operation
        with self.assertRaises(ValueError):
            compute_envelope(valid, valid, operation='middle')

    def test_11_original_arrays_unchanged(self):
        """Source arrays must remain strictly immutable."""
        tri_a = np.array([
            [[0.0, 0.0, 100.0], [10.0, 0.0, 110.0], [10.0, 10.0, 110.0]],
            [[0.0, 0.0, 100.0], [10.0, 10.0, 110.0], [0.0, 10.0, 100.0]]
        ], dtype=float)
        tri_b = np.array([
            [[0.0, 0.0, 110.0], [10.0, 0.0, 100.0], [0.0, 10.0, 110.0]],
            [[10.0, 0.0, 100.0], [10.0, 10.0, 100.0], [0.0, 10.0, 110.0]]
        ], dtype=float)

        copy_a = tri_a.copy()
        copy_b = tri_b.copy()

        compute_envelope(tri_a, tri_b, operation='lower')

        self.assertTrue(np.array_equal(tri_a, copy_a))
        self.assertTrue(np.array_equal(tri_b, copy_b))

    def test_12_output_orientation_topology_coverage(self):
        """Output triangles have positive 2D area (CCW), no interior overlaps, and conforming edges."""
        tri_a = np.array([
            [[0.0, 0.0, 10.0], [10.0, 0.0, 15.0], [5.0, 10.0, 12.0]]
        ], dtype=float)
        tri_b = np.array([
            [[2.0, 1.0, 12.0], [8.0, 1.0, 11.0], [5.0, 8.0, 14.0]]
        ], dtype=float)

        res = compute_envelope(tri_a, tri_b, operation='lower')
        triangles = res['triangles']
        self.assertGreater(len(triangles), 0)

        # Orientation: all 2D triangles must have positive signed area (CCW)
        for t in triangles:
            p0, p1, p2 = t[0], t[1], t[2]
            signed_area = 0.5 * ((p1[0] - p0[0]) * (p2[1] - p0[1]) - (p2[0] - p0[0]) * (p1[1] - p0[1]))
            self.assertGreater(signed_area, 1e-12)

        _verify_triangles_conforming(triangles)

    def test_13_output_budget_exceeded(self):
        """Exceeding max_output_triangles raises ValueError rather than silent truncation."""
        tri_a = np.array([
            [[0.0, 0.0, 100.0], [10.0, 0.0, 110.0], [10.0, 10.0, 110.0]],
            [[0.0, 0.0, 100.0], [10.0, 10.0, 110.0], [0.0, 10.0, 100.0]]
        ], dtype=float)
        tri_b = np.array([
            [[0.0, 0.0, 110.0], [10.0, 0.0, 100.0], [0.0, 10.0, 110.0]],
            [[10.0, 0.0, 100.0], [10.0, 10.0, 100.0], [0.0, 10.0, 110.0]]
        ], dtype=float)

        # Budget is 2 triangles, but this case produces 6 triangles
        with self.assertRaises(ValueError) as cm:
            compute_envelope(tri_a, tri_b, max_output_triangles=2)
        self.assertIn("budget", str(cm.exception).lower())

    def test_14_empty_input_lists(self):
        """Empty input lists or (0, 3, 3) arrays return explicit empty envelope."""
        res1 = compute_envelope([], [])
        self.assertTrue(res1['checks']['empty'])
        self.assertEqual(res1['triangles'], [])
        self.assertEqual(res1['contributors'], [])
        self.assertEqual(res1['coverage'], 'intersection')

        res2 = compute_envelope(np.empty((0, 3, 3)), np.empty((0, 3, 3)))
        self.assertTrue(res2['checks']['empty'])
        self.assertEqual(res2['triangles'], [])

    def test_15_inconsistent_heights_along_shared_edge_rejected(self):
        """TIN with inconsistent heights along shared edge/vertex raises ValueError."""
        # Triangle 1 and Triangle 2 share edge (0,0)-(2,0), but with different Z (10 vs 20)
        bad_tin = np.array([
            [[0.0, 0.0, 10.0], [2.0, 0.0, 10.0], [0.0, 2.0, 10.0]],
            [[0.0, 0.0, 20.0], [2.0, 0.0, 20.0], [1.0, -1.0, 20.0]]
        ], dtype=float)
        valid = np.array([[[0.0, 0.0, 5.0], [2.0, 0.0, 5.0], [0.0, 2.0, 5.0]]])

        with self.assertRaises(ValueError) as cm:
            compute_envelope(bad_tin, valid)
        self.assertIn("inconsistent heights", str(cm.exception).lower())

    def test_16_determinism_independent_of_input_triangle_order(self):
        """Permuting input triangle order produces identical output area and matching geometry."""
        tri_a = np.array([
            [[0.0, 0.0, 100.0], [10.0, 0.0, 110.0], [10.0, 10.0, 110.0]],
            [[0.0, 0.0, 100.0], [10.0, 10.0, 110.0], [0.0, 10.0, 100.0]]
        ], dtype=float)
        tri_b = np.array([
            [[0.0, 0.0, 110.0], [10.0, 0.0, 100.0], [0.0, 10.0, 110.0]],
            [[10.0, 0.0, 100.0], [10.0, 10.0, 100.0], [0.0, 10.0, 110.0]]
        ], dtype=float)

        res_forward = compute_envelope(tri_a, tri_b, operation='lower')
        res_reversed = compute_envelope(tri_a[::-1], tri_b[::-1], operation='lower')

        area_fwd = sum(Polygon([(p[0], p[1]) for p in t]).area for t in res_forward['triangles'])
        area_rev = sum(Polygon([(p[0], p[1]) for p in t]).area for t in res_reversed['triangles'])
        self.assertAlmostEqual(area_fwd, area_rev, places=6)
        self.assertEqual(len(res_forward['triangles']), len(res_reversed['triangles']))


    def test_small_valid_surface_uses_squared_length_for_area_tolerance(self):
        side = 0.004
        a = np.array([[[0, 0, 100], [side, 0, 100], [side, side, 100]],
                      [[0, 0, 100], [side, side, 100], [0, side, 100]]], dtype=float)
        b = a.copy()
        b[:, :, 2] += 1
        result = compute_envelope(a, b, tolerance_m=1e-5)
        actual_area = sum(Polygon(np.asarray(t)[:, :2]).area for t in result['triangles'])
        self.assertAlmostEqual(actual_area, side * side, places=12)
        self.assertEqual(len(result['contributors']), len(result['triangles']))

    def test_small_shared_edge_discontinuity_is_not_hidden_by_lower_other_surface(self):
        a = np.array([[[0, 0, 100], [1, 0, 100], [1, 1, 100]],
                      [[0, 0, 100.00001], [1, 1, 100.00001], [0, 1, 100.00001]]])
        b = a.copy()
        b[:, :, 2] = 90
        with self.assertRaisesRegex(ValueError, 'inconsistent heights'):
            compute_envelope(a, b, tolerance_m=1e-8)

    def test_output_budget_is_an_integer_count(self):
        a = [[[0, 0, 0], [1, 0, 0], [0, 1, 0]]]
        for budget in (1.5, True):
            with self.subTest(budget=budget), self.assertRaises(ValueError):
                compute_envelope(a, a, max_output_triangles=budget)


if __name__ == '__main__':
    unittest.main()
