import sys
from pathlib import Path
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from surpac_bridge.native_parameter_sources import extract_parameter_specs
from surpac_bridge.native_parameters import render_body

class NamedTutorialForms(unittest.TestCase):
    def test_road_form_and_table_from_exact_literal_call(self):
        source='''set result [SclFunction "DESIGN HORIZONTAL ALIGNMENT" {
source_dataset="road.str"
source_string="1"
source_segment="0"
frmhorizontal_road_table={{
output_string="2"
curve_table=table { Locked radius transition_length super_elevation } {{"N" "20" "0" "0"}}
}}
select_point={{objectx="0" objecty="0" objectz="0"}}
}]'''
        specs=extract_parameter_specs(source,'DESIGN HORIZONTAL ALIGNMENT')
        form=specs['forms']['frmhorizontal_road_table']
        self.assertEqual(form['curve_table']['columns'],['Locked','radius','transition_length','super_elevation'])
        self.assertEqual(specs['parameters']['source_dataset'],'scalar')
        self.assertNotIn('select_point',specs['forms'])
        body=render_body({}, {'frmhorizontal_road_table':{'output_string':2,
            'curve_table':{'columns':['Locked','radius','transition_length','super_elevation'],
                           'rows':[['N',20,0,0]]}}},parameter_specs=specs,mode='apply')
        self.assertIn('frmhorizontal_road_table=',body)
        self.assertIn('curve_table=table',body)
    def test_unrelated_command_forms_are_not_admitted(self):
        source='SclFunction "OTHER COMMAND" {frmOther={{field="value"}}}'
        with self.assertRaises(ValueError):
            extract_parameter_specs(source,'DESIGN HORIZONTAL ALIGNMENT')
