import copy
import importlib.util
from pathlib import Path
import unittest

path=Path(__file__).resolve().parents[1]/'examples/operational_data/prepare_observations.py'
spec=importlib.util.spec_from_file_location('observations',path)
module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

BASE=dict(coordinate_unit='metre',axis='X_E_Y_N_Z_UP',coordinate_reference='LOCAL UNKNOWN',
          source_evidence='Synthetic fixture contract',data_kind='SYNTHETIC')


class OperationalTests(unittest.TestCase):
    def test_uniform_measured_vector_and_missing_marker(self):
        rows=[dict(marker_id='A',before_x=1,before_y=2,before_z=3,after_x=3,after_y=1,after_z=3.5),
              dict(marker_id='B',before_x=10,before_y=20,before_z=30,after_x=12,after_y=19,after_z=30.5),
              dict(marker_id='C',before_x=1,before_y=2,before_z=3,after_x='',after_y='',after_z='')]
        c=dict(BASE,method='uniform_translation',uniformity_tolerance_m=.001)
        before=copy.deepcopy(rows)
        result=module.prepare_blast_translation(rows,c)
        self.assertEqual(result['delta_xyz_m'],[2,-1,.5])
        self.assertEqual(result['used_marker_ids'],['A','B'])
        self.assertEqual(result['excluded'][0]['marker_id'],'C')
        self.assertEqual(rows,before)
        rows[1]['after_x']=14
        with self.assertRaisesRegex(ValueError,'Nonuniform'):
            module.prepare_blast_translation(rows,c)

    def monitoring(self, values=(0,12)):
        c=dict(BASE,displacement_unit='millimetre',threshold_unit='millimetre_per_day',
               threshold=10,threshold_source='Synthetic demonstration rule',negative_change_policy='review')
        rows=[dict(sensor_id='A',timestamp=f'2026-11-0{i+1}T00:00:00Z',x=1000,y=2000,z=100,
                   displacement=v) for i,v in enumerate(values)]
        return rows,c

    def test_mm_rate_and_native_metre_coordinates(self):
        rows,c=self.monitoring()
        result=module.prepare_monitoring(rows[::-1],c,'new-id')
        self.assertEqual(result['states'][0]['rate_mm_per_day'],12)
        p=result['native_request']['points'][0]
        self.assertEqual((p['x'],p['y'],p['z']),(1000,2000,100))
        self.assertEqual(p['d3'],'12 mm/day')
        self.assertEqual(p['additional_descriptions']['d4'],'RULE_EXCEEDED')
        self.assertFalse(result['alarm_delivered'])

    def test_missing_is_unknown_not_zero(self):
        rows,c=self.monitoring(('',12))
        r=module.prepare_monitoring(rows,c,'new-id')
        self.assertIsNone(r['states'][0]['rate_mm_per_day'])
        self.assertEqual(r['states'][0]['state'],'UNKNOWN')

    def test_negative_change_needs_review(self):
        rows,c=self.monitoring((12,0))
        self.assertEqual(module.prepare_monitoring(rows,c,'new-id')['states'][0]['state'],'REVIEW_DECREASE')

    def test_duplicate_timestamp_refused(self):
        rows,c=self.monitoring()
        rows[1]['timestamp']=rows[0]['timestamp']
        with self.assertRaises(ValueError): module.prepare_monitoring(rows,c,'new-id')

    def test_unknown_units_and_naive_time_refused(self):
        rows,c=self.monitoring()
        c['displacement_unit']='metre'
        with self.assertRaises(ValueError): module.prepare_monitoring(rows,c,'new-id')
        rows,c=self.monitoring()
        rows[0]['timestamp']='2026-11-01T00:00:00'
        with self.assertRaises(ValueError): module.prepare_monitoring(rows,c,'new-id')

    def test_nonfinite_and_changed_station_refused(self):
        for key,value in [('x',float('nan')),('displacement',float('inf')),('x',1002)]:
            rows,c=self.monitoring()
            rows[1][key]=value
            with self.assertRaises(ValueError): module.prepare_monitoring(rows,c,'new-id')

    def test_rate_overflow_refused(self):
        rows,c=self.monitoring((-1e308,1e308))
        with self.assertRaises(ValueError): module.prepare_monitoring(rows,c,'new-id')


if __name__=='__main__': unittest.main()
