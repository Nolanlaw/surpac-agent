"""Literal nested records retain native null without admitting code or paths."""
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'tools')]
from surpac_bridge.native_parameter_sources import extract_parameter_specs
from surpac_bridge.native_parameters import render_body
from surpac_bridge.native_functions import _validate_locations, declared_specs
from native_functions_mcp import FunctionOpenInput

EXAMPLE = '''SclFunction "DHL DATABASE DEFINITION" {
  frmcreateDatabase={ {
    opt_fields5={
      {opt_field_for_table5="gold" opt_type_for_table5="character"
       opt_length_for_table5="10" opt_decimals_for_table5=null}
      {opt_field_for_table5="code" opt_type_for_table5="character"
       opt_length_for_table5="20" opt_decimals_for_table5=""}
    }
  } }
}'''


class NativeRecordRowsTests(unittest.TestCase):
    def setUp(self):
        self.spec = extract_parameter_specs(EXAMPLE, 'DHL DATABASE DEFINITION')
        self.rows = {'frmcreateDatabase': {'opt_fields5': {'records': [
            dict(opt_field_for_table5='gold', opt_type_for_table5='character',
                opt_length_for_table5=10, opt_decimals_for_table5=None),
            dict(opt_field_for_table5='code', opt_type_for_table5='character',
                opt_length_for_table5=20, opt_decimals_for_table5='') ]}}}

    def test_source_pinned_records_render_two_rows_and_distinct_null_and_empty(self):
        fields = self.spec['forms']['frmcreateDatabase']['opt_fields5']['record_fields']
        self.assertEqual(fields['opt_decimals_for_table5'], 'nullable_scalar')
        self.assertEqual(fields['opt_length_for_table5'], 'scalar')
        body = render_body({}, self.rows, parameter_specs=self.spec, mode='apply')
        self.assertIn('opt_fields5={{', body)
        self.assertIn('opt_decimals_for_table5=null', body)
        self.assertIn('opt_decimals_for_table5=""', body)
        self.assertIn('opt_length_for_table5="20"', body)
        self.assertNotIn('opt_fields5=table', body)
        model = FunctionOpenInput(session_id='sp-test', command_id='create',
            function_name='DHL DATABASE DEFINITION', catalog_sha256='1'*64,
            forms=self.rows, mode='apply')
        self.assertEqual(model.model_dump()['forms'], self.rows)

    def test_unknown_reserved_null_and_executable_values_are_rejected(self):
        import copy
        for key, value in [('unknown', 'x'), ('_action', 'apply'),
                           ('opt_length_for_table5', None),
                           ('opt_field_for_table5', '[exec bad]')]:
            rows = copy.deepcopy(self.rows)
            rows['frmcreateDatabase']['opt_fields5']['records'][0][key] = value
            with self.assertRaises(ValueError):
                render_body({}, rows, parameter_specs=self.spec, mode='apply')

    def test_source_callbacks_duplicate_fields_and_dynamic_values_are_not_metadata(self):
        for body in ['x="a" x="b"', 'x=[exec bad]', 'x="a"; set bad 1',
                     '_action="apply"', 'if {1} {x="bad"}']:
            text = 'SclFunction "X" {frm12345={ {fields={ {' + body + '} }} }}'
            with self.assertRaises(ValueError):
                extract_parameter_specs(text, 'X')

    def test_record_limits_and_nested_file_paths_are_checked(self):
        too_many = {'frmcreateDatabase': {'opt_fields5': {'records': [{}] * 10001}}}
        with self.assertRaisesRegex(ValueError, '10000'):
            render_body({}, too_many, parameter_specs=self.spec, mode='apply')
        spec = {'forms': {'frm12345': {'records': {'record_fields': {'filename': 'scalar'}}}}}
        form = {'frm12345': {'records': {'records': [{'filename': '../original.str'}]}}}
        # The payload is data, but still must satisfy the native path boundary.
        render_body({}, form, parameter_specs=spec, mode='apply')
        with tempfile.TemporaryDirectory() as path:
            with self.assertRaisesRegex(ValueError, 'owned work-copy'):
                _validate_locations(Path(path), form, None)

    def test_literal_metadata_shape_conflict_is_not_silently_replaced(self):
        definitions = {'frmcreateDatabase': dict(literal_parameters_available=True,
            fields={'opt_fields5': {'kind':'field'}}, tables={})}
        with self.assertRaisesRegex(ValueError, 'structure'):
            declared_specs({'frmcreateDatabase':['opt_fields5']}, definitions, self.spec)

    def test_outer_repetition_and_regular_tables_still_coexist(self):
        example = '''SclFunction "X" {frm12345={ {items=table {id value} {{1 2}}} }}'''
        spec = extract_parameter_specs(example, 'X')
        forms = {'frm12345': [{'items': {'columns':['id','value'], 'rows':[[1,2]]}},
                              {'items': {'columns':['id','value'], 'rows':[[3,4]]}}]}
        rendered = render_body({}, forms, parameter_specs=spec, mode='apply')
        self.assertIn('items=table {id value} {{"1" "2"}}', rendered)
        self.assertIn('items=table {id value} {{"3" "4"}}', rendered)


if __name__ == '__main__':
    unittest.main()
