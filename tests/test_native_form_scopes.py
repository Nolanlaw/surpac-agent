"""Different shipped form IDs stay bound to the exact command's mapped file."""
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from surpac_bridge.native_functions import declared_forms, declared_specs
from surpac_bridge.native_parameters import render_body


class FormScopeTests(unittest.TestCase):
    def test_same_actual_id_from_two_files_never_becomes_a_global_union(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            (directory / '00001.tcl').write_text('GuidoForm form { GuidoField x { -format double } }')
            (directory / '00002.tcl').write_text('GuidoForm form { GuidoField y { -format double } }')
            functions = {'FIRST': {'frm00001': []}, 'SECOND': {'frm00002': []}}
            definitions, _ = declared_forms(functions, directory)
            self.assertNotIn('form', definitions)
            first, second = functions['FIRST'], functions['SECOND']
            self.assertEqual(first, {'frm00001': ['x']})
            self.assertEqual(second, {'frm00002': ['y']})
            self.assertEqual(definitions['frm00001']['declaration_form_id'], 'form')
            body = render_body(first, {'frm00001': {'x': 2}},
                               parameter_specs=declared_specs(first, definitions), mode='apply')
            self.assertIn('frm00001={{_action="apply"', body)
            self.assertIn('x="2"', body)
            with self.assertRaises(ValueError):
                render_body(first, {'frm00001': {'y': 2}},
                            parameter_specs=declared_specs(first, definitions), mode='apply')

    def test_named_file_context_is_retained_when_class_name_differs(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            (directory / 'SomeOperation.tcl').write_text('GuidoForm form { GuidoField distance { -format double } }')
            functions = {'SOME OPERATION': {}}
            definitions, _ = declared_forms(functions, directory)
            self.assertEqual(functions['SOME OPERATION'], {'SomeOperation': ['distance']})
            self.assertTrue(definitions['SomeOperation']['literal_parameters_available'])
            self.assertNotIn('form', definitions)


if __name__ == '__main__':
    unittest.main()
