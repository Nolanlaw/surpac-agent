"""Analytic checks for full-segment XY orientation used before pit offsets."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from surpac_bridge.geometry_query import query_geometry


def rows(points, segment=0):
    return [dict(string_id=1, segment_index=segment, point_index=i,
                 x=x, y=y, z=z) for i, (x, y, z) in enumerate(points)]


class WindingTests(unittest.TestCase):
    square = [(0, 0, 1), (10, 0, 1), (10, 10, 1), (0, 10, 1), (0, 0, 1)]

    def item(self, points):
        return query_geometry(rows(points), kind='segment')['items'][0]

    def test_both_orientations(self):
        ccw, cw = self.item(self.square), self.item(self.square[::-1])
        self.assertEqual((ccw['xy_winding'], ccw['signed_xy_area']),
                         ('COUNTERCLOCKWISE', 100))
        self.assertEqual((cw['xy_winding'], cw['signed_xy_area']), ('CLOCKWISE', -100))
        self.assertTrue(ccw['xy_projection_horizontal'])

    def test_open_does_not_imply_closed_polygon(self):
        item = self.item(self.square[:-1])
        self.assertEqual(item['xy_winding'], 'OPEN')
        self.assertIsNone(item['signed_xy_area'])

    def test_zero_projected_area(self):
        item = self.item([(0, 0, 0), (0, 0, 10), (0, 0, 0)])
        self.assertEqual(item['xy_winding'], 'DEGENERATE')
        self.assertFalse(item['xy_projection_horizontal'])

    def test_large_grid_retains_small_area(self):
        item = self.item([(x + 1e12, y + 1e12, z) for x, y, z in self.square])
        self.assertEqual(item['signed_xy_area'], 100)

    def test_xy_closure_does_not_mask_different_z(self):
        pts = self.square[:-1] + [(0, 0, 3)]
        self.assertEqual(self.item(pts)['xy_winding'], 'OPEN')

    def test_segment_page_keeps_complete_area(self):
        data = rows(self.square) + rows(self.square[::-1], 1)
        result = query_geometry(data, kind='segment', limit=1, offset=1)
        self.assertEqual(result['matched_count'], 2)
        self.assertEqual(result['items'][0]['signed_xy_area'], -100)

    def test_self_crossing_is_algebraic_only(self):
        item = self.item([(0, 0, 0), (10, 10, 0), (0, 10, 0), (10, 0, 0), (0, 0, 0)])
        self.assertEqual(item['signed_xy_area'], 0)
        self.assertEqual(item['xy_winding'], 'DEGENERATE')


if __name__ == '__main__':
    unittest.main()
