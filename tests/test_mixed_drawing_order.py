import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from surpac_bridge.session_commands import build_drawing_rows, verify_geometry


class MixedDrawingOrder(unittest.TestCase):
    def test_mixed_native_string_order(self):
        rows=build_drawing_rows(polylines=[dict(string_id=50,points=[[0,0,0],[1,0,0]])],
            points=[dict(string_id=3,x=3,y=0,z=0,d1='C'),dict(string_id=1,x=1,y=0,z=0,d1='A')],
            geometry_label='SYNTHETIC')
        self.assertEqual([(r['string_id'],r['point_index']) for r in rows],[(1,0),(3,0),(50,0),(50,1)])
        self.assertEqual(rows[0]['d1'],'A')

    def test_invalid_group_order_still_refused(self):
        with self.assertRaises(ValueError):
            build_drawing_rows(points=[dict(string_id=1,segment_index=1,x=1,y=1,z=1)],geometry_label='SYNTHETIC')

    def test_original_geometry_order_verification_not_weakened(self):
        rows=build_drawing_rows(points=[dict(string_id=1,x=1,y=1,z=1),dict(string_id=2,x=2,y=2,z=2)])
        with self.assertRaises(ValueError): verify_geometry(rows,rows[::-1])


if __name__=='__main__': unittest.main()
