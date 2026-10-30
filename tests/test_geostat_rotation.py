"""Tests for arbitrary rotated search metric in geostat.py.

Convention under test:
    Native angles: rotation = [bearing, plunge, dip] in signed degrees.
    Sequence: Z-X-Y left-right-left (L-R-L).
    Axes: major = Y, semi-major = X, minor = Z.
    Signed machine rotations:
        Rz(-bearing) @ Rx(plunge) @ Ry(-dip)
    Metric transform:
        worldXYZ @ body_to_world * [semi_ratio, 1.0, minor_ratio]
    Status:
        Native orientation verification pending Main.
"""
import math
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from surpac_bridge.geostat import (
    neighbours,
    rotation_matrix_zxy,
    transform,
)


class TestRotationMatrixBasis(unittest.TestCase):
    """Test orthogonality, determinant, and inverse basis of rotation_matrix_zxy."""

    def test_identity(self):
        r0 = rotation_matrix_zxy([0.0, 0.0, 0.0])
        np.testing.assert_allclose(r0, np.eye(3), atol=1e-14)

    def test_orthogonal_and_determinant(self):
        test_cases = [
            [0.0, 0.0, 0.0],
            [45.0, 0.0, 0.0],
            [0.0, 30.0, 0.0],
            [0.0, 0.0, -60.0],
            [35.0, -25.0, 70.0],
            [135.0, 45.0, -30.0],
            [-75.0, -50.0, -110.0],
            [360.0, 720.0, -180.0],
        ]
        for angles in test_cases:
            with self.subTest(angles=angles):
                r = rotation_matrix_zxy(angles)
                np.testing.assert_allclose(r @ r.T, np.eye(3), atol=1e-12)
                np.testing.assert_allclose(r.T @ r, np.eye(3), atol=1e-12)
                det = np.linalg.det(r)
                self.assertAlmostEqual(det, 1.0, places=12)

    def test_inverse_basis(self):
        angles = [42.0, -33.0, 55.0]
        r = rotation_matrix_zxy(angles)
        r_inv = r.T
        np.testing.assert_allclose(r @ r_inv, np.eye(3), atol=1e-14)
        np.testing.assert_allclose(r_inv @ r, np.eye(3), atol=1e-14)

        # Basis vectors roundtrip
        basis = np.eye(3)
        rotated = basis @ r
        restored = rotated @ r_inv
        np.testing.assert_allclose(restored, basis, atol=1e-14)

    def test_single_axis_rotations(self):
        # 90 deg bearing (about Z, left rotation = -90 deg)
        # Rz(-90) turns world X into -Y in column or maps world [1, 0, 0] @ R to [0, 1, 0]
        r_z90 = rotation_matrix_zxy([90.0, 0.0, 0.0])
        world_x = np.array([1.0, 0.0, 0.0])
        body = world_x @ r_z90
        # world +X maps to body +Y (major axis)
        np.testing.assert_allclose(body, [0.0, 1.0, 0.0], atol=1e-14)

        # 90 deg plunge (about X, right rotation = +90 deg)
        # Rx(+90) row vector multiplication: [0, 1, 0] @ Rx(90) = [0, 0, -1]
        r_x90 = rotation_matrix_zxy([0.0, 90.0, 0.0])
        world_y = np.array([0.0, 1.0, 0.0])
        body_y = world_y @ r_x90
        np.testing.assert_allclose(body_y, [0.0, 0.0, -1.0], atol=1e-14)

        # 90 deg dip (about Y, left rotation = -90 deg)
        # Ry(-90) row vector multiplication: [0, 0, 1] @ Ry(-90) = [1, 0, 0]
        r_y90 = rotation_matrix_zxy([0.0, 0.0, 90.0])
        world_z = np.array([0.0, 0.0, 1.0])
        body_z = world_z @ r_y90
        np.testing.assert_allclose(body_z, [1.0, 0.0, 0.0], atol=1e-14)

    def test_signed_angles_preserved(self):
        r_pos = rotation_matrix_zxy([0.0, 45.0, 0.0])
        r_neg = rotation_matrix_zxy([0.0, -45.0, 0.0])
        # Rx(45) and Rx(-45) must be transposes of each other
        np.testing.assert_allclose(r_pos @ r_neg, np.eye(3), atol=1e-14)
        self.assertFalse(np.allclose(r_pos, r_neg))


class TestTransformValidation(unittest.TestCase):
    """Test strict validation rules for transform parameters."""

    def setUp(self):
        self.pt = [10.0, 20.0, 30.0]

    def test_reject_bool_in_angles(self):
        with self.assertRaises(ValueError):
            transform(self.pt, rotation=[True, 0.0, 0.0], semi_ratio=2.0, minor_ratio=3.0)
        with self.assertRaises(ValueError):
            transform(self.pt, rotation=[0.0, False, 0.0], semi_ratio=2.0, minor_ratio=3.0)
        with self.assertRaises(ValueError):
            transform(self.pt, rotation=[0.0, 0.0, True], semi_ratio=2.0, minor_ratio=3.0)

    def test_reject_nonfinite_in_angles(self):
        with self.assertRaises(ValueError):
            transform(self.pt, rotation=[math.nan, 0.0, 0.0], semi_ratio=2.0, minor_ratio=3.0)
        with self.assertRaises(ValueError):
            transform(self.pt, rotation=[0.0, math.inf, 0.0], semi_ratio=2.0, minor_ratio=3.0)
        with self.assertRaises(ValueError):
            transform(self.pt, rotation=[0.0, 0.0, -math.inf], semi_ratio=2.0, minor_ratio=3.0)

    def test_reject_invalid_angle_length_and_type(self):
        with self.assertRaises(ValueError):
            transform(self.pt, rotation=[0.0, 0.0], semi_ratio=2.0, minor_ratio=3.0)
        with self.assertRaises(ValueError):
            transform(self.pt, rotation=[0.0, 0.0, 0.0, 0.0], semi_ratio=2.0, minor_ratio=3.0)
        with self.assertRaises(ValueError):
            transform(self.pt, rotation=[], semi_ratio=2.0, minor_ratio=3.0)
        with self.assertRaises(ValueError):
            transform(self.pt, rotation="123", semi_ratio=2.0, minor_ratio=3.0)
        with self.assertRaises(ValueError):
            transform(self.pt, rotation=123, semi_ratio=2.0, minor_ratio=3.0)

    def test_reject_bool_in_ratios(self):
        with self.assertRaises(ValueError):
            transform(self.pt, rotation=[0.0, 0.0, 0.0], semi_ratio=True, minor_ratio=2.0)
        with self.assertRaises(ValueError):
            transform(self.pt, rotation=[0.0, 0.0, 0.0], semi_ratio=2.0, minor_ratio=True)
        with self.assertRaises(ValueError):
            transform(self.pt, ratio=True)

    def test_reject_nonfinite_in_ratios(self):
        with self.assertRaises(ValueError):
            transform(self.pt, rotation=[0.0, 0.0, 0.0], semi_ratio=math.nan, minor_ratio=2.0)
        with self.assertRaises(ValueError):
            transform(self.pt, rotation=[0.0, 0.0, 0.0], semi_ratio=2.0, minor_ratio=math.inf)

    def test_ratio_ordering(self):
        # semi_ratio < 1.0 rejected
        with self.assertRaises(ValueError):
            transform(self.pt, rotation=[0.0, 0.0, 0.0], semi_ratio=0.9, minor_ratio=2.0)
        # minor_ratio < semi_ratio rejected
        with self.assertRaises(ValueError):
            transform(self.pt, rotation=[0.0, 0.0, 0.0], semi_ratio=3.0, minor_ratio=2.0)
        # minor_ratio == semi_ratio >= 1.0 valid
        res = transform(self.pt, rotation=[0.0, 0.0, 0.0], semi_ratio=2.0, minor_ratio=2.0)
        self.assertEqual(res.shape, (3,))
        # minor_ratio > semi_ratio >= 1.0 valid
        res2 = transform(self.pt, rotation=[0.0, 0.0, 0.0], semi_ratio=2.0, minor_ratio=4.0)
        self.assertEqual(res2.shape, (3,))

    def test_require_all_together(self):
        # rotation provided without ratios
        with self.assertRaises(ValueError):
            transform(self.pt, rotation=[0.0, 0.0, 0.0])
        with self.assertRaises(ValueError):
            transform(self.pt, rotation=[0.0, 0.0, 0.0], semi_ratio=2.0)
        with self.assertRaises(ValueError):
            transform(self.pt, rotation=[0.0, 0.0, 0.0], minor_ratio=2.0)
        # ratios provided without rotation
        with self.assertRaises(ValueError):
            transform(self.pt, semi_ratio=2.0, minor_ratio=3.0)
        with self.assertRaises(ValueError):
            transform(self.pt, semi_ratio=2.0)
        with self.assertRaises(ValueError):
            transform(self.pt, minor_ratio=3.0)

    def test_reject_conflicting_legacy_axis_or_ratio(self):
        # Conflicting axis
        with self.assertRaises(ValueError):
            transform(self.pt, axis="x", rotation=[0.0, 0.0, 0.0], semi_ratio=2.0, minor_ratio=3.0)
        with self.assertRaises(ValueError):
            transform(self.pt, axis="y", rotation=[0.0, 0.0, 0.0], semi_ratio=2.0, minor_ratio=3.0)
        with self.assertRaises(ValueError):
            transform(self.pt, axis="z", rotation=[0.0, 0.0, 0.0], semi_ratio=2.0, minor_ratio=3.0)
        # Conflicting ratio
        with self.assertRaises(ValueError):
            transform(self.pt, ratio=3.0, rotation=[0.0, 0.0, 0.0], semi_ratio=2.0, minor_ratio=3.0)

    def test_coordinate_validation(self):
        with self.assertRaises(ValueError):
            transform([math.nan, 0.0, 0.0])
        with self.assertRaises(ValueError):
            transform([1.0, 2.0])  # not 3D
        with self.assertRaises(ValueError):
            transform([1.0, 2.0, 3.0, 4.0])  # not 3D


class TestTransformBehavior(unittest.TestCase):
    """Test transform numerical behavior, correspondence, and invariants."""

    def test_backward_compatibility_iso(self):
        pts = [[1.0, 2.0, 3.0], [4.0, 5.0, 6.0]]
        res_default = transform(pts)
        res_iso = transform(pts, axis="iso", ratio=2.0)
        np.testing.assert_allclose(res_default, pts)
        np.testing.assert_allclose(res_iso, pts)

    def test_backward_compatibility_aniso(self):
        pts = np.array([[10.0, 20.0, 30.0]])
        res_x = transform(pts, axis="x", ratio=3.0)
        np.testing.assert_allclose(res_x, [[10.0, 60.0, 90.0]])
        res_y = transform(pts, axis="y", ratio=3.0)
        np.testing.assert_allclose(res_y, [[30.0, 20.0, 90.0]])
        res_z = transform(pts, axis="z", ratio=3.0)
        np.testing.assert_allclose(res_z, [[30.0, 60.0, 30.0]])

    def test_axis_aligned_correspondence(self):
        pts = np.array([
            [10.0, 20.0, 30.0],
            [-5.0, 15.0, -25.0],
            [0.0, 0.0, 0.0],
        ])
        for r in (1.0, 2.0, 3.5, 10.0):
            with self.subTest(ratio=r):
                legacy_y = transform(pts, axis="y", ratio=r)
                rot_zero = transform(pts, rotation=[0.0, 0.0, 0.0], semi_ratio=r, minor_ratio=r)
                np.testing.assert_allclose(rot_zero, legacy_y, atol=1e-12)

    def test_anisotropic_axis_scaling(self):
        # With rotation=[0,0,0], semi_ratio=2.0 (X), minor_ratio=5.0 (Z), major=1.0 (Y)
        pts = np.array([
            [10.0, 0.0, 0.0],  # along semi (X)
            [0.0, 10.0, 0.0],  # along major (Y)
            [0.0, 0.0, 10.0],  # along minor (Z)
        ])
        res = transform(pts, rotation=[0.0, 0.0, 0.0], semi_ratio=2.0, minor_ratio=5.0)
        np.testing.assert_allclose(res, [
            [20.0, 0.0, 0.0],
            [0.0, 10.0, 0.0],
            [0.0, 0.0, 50.0],
        ])

    def test_fully_rotated_invariant_distances(self):
        p1 = np.array([12.3, -45.6, 78.9])
        p2 = np.array([-23.4, 56.7, -89.1])
        p3 = np.array([0.0, 100.0, -50.0])
        pts = np.vstack([p1, p2, p3])
        orig_dists = [
            np.linalg.norm(p1 - p2),
            np.linalg.norm(p1 - p3),
            np.linalg.norm(p2 - p3),
        ]

        angles_list = [
            [0.0, 0.0, 0.0],
            [35.0, 0.0, 0.0],
            [0.0, -45.0, 0.0],
            [0.0, 0.0, 60.0],
            [42.0, -33.0, 55.0],
            [135.0, 65.0, -75.0],
            [-80.0, -20.0, 110.0],
        ]
        for angles in angles_list:
            with self.subTest(angles=angles):
                t = transform(pts, rotation=angles, semi_ratio=1.0, minor_ratio=1.0)
                d12 = np.linalg.norm(t[0] - t[1])
                d13 = np.linalg.norm(t[0] - t[2])
                d23 = np.linalg.norm(t[1] - t[2])
                self.assertAlmostEqual(d12, orig_dists[0], places=10)
                self.assertAlmostEqual(d13, orig_dists[1], places=10)
                self.assertAlmostEqual(d23, orig_dists[2], places=10)

    def test_shapes_and_empty(self):
        # 1D single point
        p1d = [1.0, 2.0, 3.0]
        r1d = transform(p1d, rotation=[10.0, 20.0, 30.0], semi_ratio=2.0, minor_ratio=3.0)
        self.assertEqual(r1d.shape, (3,))
        # 2D points
        p2d = [[1.0, 2.0, 3.0], [4.0, 5.0, 6.0]]
        r2d = transform(p2d, rotation=[10.0, 20.0, 30.0], semi_ratio=2.0, minor_ratio=3.0)
        self.assertEqual(r2d.shape, (2, 3))
        # Empty (0, 3)
        p0 = np.empty((0, 3))
        r0 = transform(p0, rotation=[10.0, 20.0, 30.0], semi_ratio=2.0, minor_ratio=3.0)
        self.assertEqual(r0.shape, (0, 3))


class TestNeighboursRotation(unittest.TestCase):
    """Test neighbours function with rotated search ellipsoid configs."""

    def setUp(self):
        self.target = [0.0, 0.0, 0.0]

    def test_legacy_neighbours_compatibility(self):
        samples = [
            {"xyz": [0.0, 10.0, 0.0], "hole_id": "H1"},
            {"xyz": [10.0, 0.0, 0.0], "hole_id": "H2"},
            {"xyz": [0.0, 0.0, 10.0], "hole_id": "H3"},
        ]
        config = {
            "axis": "y",
            "ratio": 2.0,
            "radius_m": 15.0,
            "per_hole": 1,
            "maximum": 5,
        }
        sel, dists, transformed, target = neighbours(self.target, samples, config)
        # Sample 0 along Y has distance 10.0 (scale 1.0)
        # Sample 1 along X has distance 20.0 (scale 2.0) -> exceeds 15.0
        # Sample 2 along Z has distance 20.0 (scale 2.0) -> exceeds 15.0
        self.assertEqual(sel, [0])
        self.assertAlmostEqual(dists[0], 10.0)

    def test_rotated_ellipsoid_selection(self):
        # Rotation: 90 deg bearing around Z maps world X into body Y (major axis)
        # Rz(-90) * Rx(0) * Ry(0)
        # World points:
        # p_major: [50.0, 0.0, 0.0]  -> maps to body [0.0, 50.0, 0.0], metric distance = 50.0
        # p_semi:  [0.0, 50.0, 0.0]  -> maps to body [-50.0, 0.0, 0.0], scaled by semi_ratio=2.0 -> metric distance = 100.0
        # p_minor: [0.0, 0.0, 50.0]  -> maps to body [0.0, 0.0, 50.0], scaled by minor_ratio=4.0 -> metric distance = 200.0
        samples = [
            {"xyz": [50.0, 0.0, 0.0], "hole_id": "H_MAJ"},
            {"xyz": [0.0, 50.0, 0.0], "hole_id": "H_SEMI"},
            {"xyz": [0.0, 0.0, 50.0], "hole_id": "H_MIN"},
        ]
        config = {
            "rotation": [90.0, 0.0, 0.0],
            "semi_ratio": 2.0,
            "minor_ratio": 4.0,
            "radius_m": 150.0,
            "per_hole": 1,
            "maximum": 10,
        }
        sel, dists, transformed, target = neighbours(self.target, samples, config)
        # p_major (dist 50) and p_semi (dist 100) are within radius 150.0
        # p_minor (dist 200) exceeds radius 150.0
        self.assertEqual(sel, [0, 1])
        self.assertAlmostEqual(dists[0], 50.0, places=10)
        self.assertAlmostEqual(dists[1], 100.0, places=10)
        self.assertAlmostEqual(dists[2], 200.0, places=10)

    def test_neighbours_conflicting_config_raises(self):
        samples = [{"xyz": [10.0, 0.0, 0.0], "hole_id": "H1"}]
        config = {
            "axis": "x",
            "rotation": [0.0, 0.0, 0.0],
            "semi_ratio": 2.0,
            "minor_ratio": 3.0,
            "radius_m": 50.0,
            "per_hole": 1,
            "maximum": 5,
        }
        with self.assertRaises(ValueError):
            neighbours(self.target, samples, config)

    def test_neighbours_missing_ratios_raises(self):
        samples = [{"xyz": [10.0, 0.0, 0.0], "hole_id": "H1"}]
        config = {
            "rotation": [0.0, 0.0, 0.0],
            "radius_m": 50.0,
            "per_hole": 1,
            "maximum": 5,
        }
        with self.assertRaises(ValueError):
            neighbours(self.target, samples, config)

    def test_empty_samples(self):
        config = {
            "rotation": [30.0, 20.0, 10.0],
            "semi_ratio": 2.0,
            "minor_ratio": 3.0,
            "radius_m": 50.0,
            "per_hole": 1,
            "maximum": 5,
        }
        sel, dists, transformed, target = neighbours(self.target, [], config)
        self.assertEqual(sel, [])
        self.assertEqual(len(dists), 0)
        self.assertEqual(transformed.shape, (0, 3))
        self.assertEqual(target.shape, (3,))


if __name__ == "__main__":
    unittest.main()
