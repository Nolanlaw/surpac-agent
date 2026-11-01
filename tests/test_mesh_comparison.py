import sys
import unittest
from pathlib import Path
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from surpac_bridge.mesh_comparison import compare_triangles


class MeshComparisonTests(unittest.TestCase):
    def setUp(self):
        self.expected = np.array([[[0,0,100],[10,0,110],[0,10,100]],
            [[10,0,110],[10,10,110],[0,10,100]]], dtype=float)

    def test_native_face_and_vertex_reordering_is_accepted_without_matching_ids(self):
        native = self.expected[::-1, [2,0,1], :].copy()
        native[0,0,2] += 2e-9
        result = compare_triangles(self.expected, native, 1e-8)
        self.assertTrue(result['triangle_connectivity_preserved'])
        self.assertLess(result['max_xyz_error_m'], 1e-8)

    def test_changed_geometry_connectivity_or_face_count_is_rejected(self):
        native = self.expected.copy()
        native[1,0,2] += 0.02
        with self.assertRaisesRegex(ValueError, 'differ'):
            compare_triangles(self.expected, native, 1e-8)
        with self.assertRaises(ValueError):
            compare_triangles(self.expected, self.expected[:1], 1e-8)
        duplicate = np.repeat(self.expected[:1], 2, axis=0)
        with self.assertRaisesRegex(ValueError, 'ambiguous'):
            compare_triangles(duplicate, duplicate, 1e-8)

    def test_nonfinite_geometry_and_invalid_tolerance_are_rejected(self):
        native = self.expected.copy()
        native[0,0,0] = float('nan')
        with self.assertRaises(ValueError):
            compare_triangles(self.expected, native, 1e-8)
        for tolerance in (0, -1, True, float('inf')):
            with self.assertRaises(ValueError):
                compare_triangles(self.expected, self.expected, tolerance)


if __name__ == '__main__':
    unittest.main()
