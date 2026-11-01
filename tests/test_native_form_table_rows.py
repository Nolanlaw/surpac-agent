"""Recorded form tables compile as repeated forms with bounded literal cells."""
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'tools')]
from surpac_bridge.native_parameter_sources import extract_parameter_specs
from surpac_bridge.native_parameters import render_body
from surpac_bridge.native_functions import declared_specs, _validate_locations
from native_functions_mcp import FunctionOpenInput

IMPORT = '''SclFunction "LOAD DATABASE" {
  frm10053=table {scroll_1} {
    {table {include_field field_column field_length} {
      {"Y" "1" null} {"N" null null}}}
  }
  frm10056=table {overlapping_samples maximum_errors scroll_1} {
    {"Y" "50" table {text_file_name load_type} {{"a.txt" "Ins/Upd"}}}
    {"N" "10" table {text_file_name load_type} {{"b.txt" "Insert"}}}
  }
  points=table {x y z} {{1 2 3}}
}
SclFunction "OTHER" {frm99999=table {unrelated} {{1}}}
'''

REPORT = '''SclFunction "DRILLING REPORT" {
  frm70058={{attributes=table {attribute title right_align dp} {
    {"number" "Hole" "Y" null} {"length" "Length" "Y" "1"}
  }}}
}'''


class FormTableRowsTests(unittest.TestCase):
    def test_outer_rows_are_forms_and_inner_tables_keep_exact_columns(self):
        specs = extract_parameter_specs(IMPORT, 'LOAD DATABASE')
        self.assertEqual(set(specs['forms']), {'frm10053', 'frm10056'})
        self.assertEqual(specs['parameters'], {'points': {'columns': ['x', 'y', 'z']}})
        self.assertEqual(specs['forms']['frm10053']['scroll_1'], {
            'columns': ['include_field', 'field_column', 'field_length'],
            'nullable_columns': ['field_column', 'field_length']})
        self.assertNotIn('frm99999', specs['forms'])
        forms = {'frm10053': {'scroll_1': {
            'columns': ['include_field', 'field_column', 'field_length'],
            'rows': [['Y', 1, None], ['N', None, None]]}},
            'frm10056': [dict(overlapping_samples=v, maximum_errors=n, scroll_1={
                'columns': ['text_file_name', 'load_type'], 'rows': [[name, 'Insert']]})
                for v, n, name in [('Y', 50, 'a.txt'), ('N', 10, 'b.txt')]]}
        validated = FunctionOpenInput(session_id='owned', command_id='import',
            function_name='LOAD DATABASE', catalog_sha256='a' * 64, forms=forms)
        body = render_body({}, forms=validated.model_dump()['forms'], parameter_specs=specs, mode='apply')
        self.assertIn('frm10053={{_action="apply"', body)
        self.assertIn('scroll_1=table {include_field field_column field_length} {{"Y" "1" null} {"N" null null}}', body)
        self.assertEqual(body.count('maximum_errors='), 2)
        self.assertIn('"b.txt" "Insert"', body)

    def test_null_and_empty_string_are_distinct_and_undeclared_null_refuses(self):
        specs = extract_parameter_specs(REPORT, 'DRILLING REPORT')
        columns = ['attribute', 'title', 'right_align', 'dp']
        forms = {'frm70058': {'attributes': {'columns': columns,
            'rows': [['number', 'Hole', 'Y', None], ['length', 'Length', 'Y', '']]}}}
        body = render_body({}, forms=forms, parameter_specs=specs, mode='apply')
        self.assertIn('{"number" "Hole" "Y" null}', body)
        self.assertIn('{"length" "Length" "Y" ""}', body)
        forms['frm70058']['attributes']['rows'][0][1] = None
        with self.assertRaisesRegex(ValueError, 'Null was not declared'):
            render_body({}, forms=forms, parameter_specs=specs)

    def test_pinned_nullability_survives_installed_table_metadata(self):
        documented = extract_parameter_specs(REPORT, 'DRILLING REPORT')
        definition = dict(literal_parameters_available=True, fields={}, tables={
            'attributes': dict(columns={name: {} for name in ['attribute', 'title', 'right_align', 'dp']})})
        specs = declared_specs({'frm70058': ['attributes']}, {'frm70058': definition}, documented)
        self.assertEqual(specs['forms']['frm70058']['attributes']['nullable_columns'], ['dp'])
        render_body({'frm70058': ['attributes']}, forms={'frm70058': {'attributes': {
            'columns': ['attribute', 'title', 'right_align', 'dp'],
            'rows': [['number', 'Hole', 'Y', None]]}}}, parameter_specs=specs)
        declared = {'parameters': {}, 'forms': {'frm1': {'items': {'columns': ['value'],
            'column_definitions': {'value': {'null': True}}}}}}
        self.assertIn('{null}', render_body({}, forms={'frm1': {'items': {
            'columns': ['value'], 'rows': [[None]]}}}, parameter_specs=declared))

    def test_recorded_named_rows_match_only_declared_table_columns(self):
        documented = extract_parameter_specs('''SclFunction "AUTOPLOT" {
            frm01120={{planesToPlot={{plot_plane=null}}}}
        }''', 'AUTOPLOT')
        definition = dict(literal_parameters_available=True, fields={}, tables={
            'planesToPlot': dict(columns={
                'plot_plane': dict(kind='checkbox', selected_value='yes', unselected_value='no'),
                'plane': dict(kind='field', format='none')})})
        specs = declared_specs({'frm01120': ['planesToPlot']}, {'frm01120': definition}, documented)
        body = render_body({}, forms={'frm01120': {'planesToPlot': {
            'records': [dict(plot_plane=None), dict(plot_plane=True)]}}},
            parameter_specs=specs, mode='apply')
        self.assertIn('planesToPlot={{plot_plane=null} {plot_plane="yes"}}', body)
        with self.assertRaisesRegex(ValueError, 'pinned official'):
            render_body({}, forms={'frm01120': {'planesToPlot': {'records': [dict(plane='unknown')]}}},
                parameter_specs=specs)
        bad = extract_parameter_specs('''SclFunction "AUTOPLOT" {
            frm01120={{planesToPlot={{invented="yes"}}}}
        }''', 'AUTOPLOT')
        with self.assertRaisesRegex(ValueError, 'record/table'):
            declared_specs({'frm01120': ['planesToPlot']}, {'frm01120': definition}, bad)

    def test_incompatible_inner_columns_and_nonliteral_form_cells_refuse(self):
        conflict = IMPORT.replace('{"b.txt" "Insert"}', '{"b.txt" "Insert"}')
        conflict = conflict.replace('{text_file_name load_type} {{"b.txt"', '{load_type text_file_name} {{"b.txt"')
        with self.assertRaisesRegex(ValueError, 'Ambiguous'):
            extract_parameter_specs(conflict, 'LOAD DATABASE')
        for cell in ('$variable', '[exec program]', '{arbitrary script}'):
            with self.assertRaises(ValueError):
                extract_parameter_specs('SclFunction "TASK" {frm10000=table {value} {{' + cell + '}}}', 'TASK')
        with self.assertRaisesRegex(ValueError, 'column count'):
            extract_parameter_specs('SclFunction "TASK" {frm10000=table {a b} {{1}}}', 'TASK')

    def test_no_recursive_public_cells_no_unbounded_form_instances(self):
        with self.assertRaises(ValueError):
            FunctionOpenInput(session_id='owned', command_id='bad', function_name='TASK',
                catalog_sha256='a' * 64, forms={'frm1': {'t': {'columns': ['x'],
                    'rows': [[{'columns': ['a'], 'rows': [[1]]}]]}}})
        with self.assertRaisesRegex(ValueError, '100 native form'):
            render_body({}, forms={'frm1': [{'a': 1}] * 101},
                parameter_specs={'parameters': {}, 'forms': {'frm1': {'a': 'scalar'}}})

    def test_nested_table_filenames_cannot_escape_the_owned_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                _validate_locations(Path(tmp), {'frm10056': {'scroll_1': {
                    'columns': ['text_file_name', 'load_type'], 'rows': [['../escape.txt', 'Insert']]}}}, {})

    def test_native_record_action_is_compiler_owned_and_file_defaults_are_explicit(self):
        text = '''SclFunction "SAVE RING" {frm70050={{filenames={
            {_action=display location="rings" rid="1" write="YES"}
        }}}}'''
        specs = extract_parameter_specs(text, 'SAVE RING')
        forms = {'frm70050': {'filenames': {'records': [dict(location='owned_ring', rid=2, write='YES')]}}}
        body = render_body({}, forms=forms, parameter_specs=specs, mode='apply')
        self.assertIn('filenames={{_action="apply" location="owned_ring" rid="2" write="YES"}}', body)
        forms['frm70050']['filenames']['records'][0]['_action'] = 'cancel'
        with self.assertRaises(ValueError):
            render_body({}, forms=forms, parameter_specs=specs, mode='apply')
        forms['frm70050']['filenames']['records'] = [dict(write='YES')]
        with self.assertRaisesRegex(ValueError, 'file-location'):
            render_body({}, forms=forms, parameter_specs=specs, mode='apply')
        with self.assertRaises(ValueError):
            extract_parameter_specs(text.replace('_action=display', '_action=[exec command]'), 'SAVE RING')


if __name__ == '__main__':
    unittest.main()
