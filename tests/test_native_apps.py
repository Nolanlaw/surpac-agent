"""Literal vendor app discovery and executable-data separation."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from surpac_bridge.native_apps import declarations, compile_call, compile_native_call, script_path
from surpac_bridge.native_functions import NativeFunctionService

SOURCE = '''GuidoApp app "SURVEY NETWORK ADJUSTMENT"
$app setParam "reportFileName" [$reportFile getCurrentValue]
$app setParam NumFixedStations $num_fixed_stations
$app setParam "FixedStation($i)" [$fixed getCurrentValue $i]
$app invoke
$app destroy
# SurveyDatabase
'''


class AppTests(unittest.TestCase):
    def native_interpreter(self, failure=False):
        try:
            import tkinter
        except ImportError:
            self.skipTest('Tcl is not available')
        tcl = tkinter.Tcl()
        tcl.eval('proc SclFunction {name body} {set ::app_name $name; set ::app_body $body; ' +
                 ('error {vendor failure}' if failure else 'return 0') + '}')
        return tcl

    def test_native_route_needs_no_jacl_gui_or_second_authenticated_connection(self):
        code = compile_native_call(declarations(SOURCE)[0],
            {'FixedStation':['[error INJECTED]'], 'NumFixedStations':1},
            '::surpac_app_'+'1'*20)
        tcl = self.native_interpreter()
        self.assertEqual(tcl.eval('info commands GuidoApp'), '')
        self.assertEqual(tcl.eval(code), '0')
        self.assertEqual(tcl.getvar('app_name'), 'SURVEY NETWORK ADJUSTMENT')
        self.assertIn('FixedStation={"[error INJECTED]"}', tcl.getvar('app_body'))
        for unsupported in ('SclRun', 'SclCreateGuidoForm', 'GuidoApp', 'open ', 'socket'):
            self.assertNotIn(unsupported, code)

    def test_native_vendor_failure_propagates_to_standard_function_receipt(self):
        code = compile_native_call(declarations(SOURCE)[0], {}, '::surpac_app_'+'2'*20)
        with self.assertRaisesRegex(Exception, 'vendor failure'):
            self.native_interpreter(failure=True).eval(code)

    def test_literal_app_and_index_fields_are_discovered_without_evaluating_values(self):
        spec = declarations(SOURCE)[0]
        self.assertEqual(spec['function_name'], 'SURVEY NETWORK ADJUSTMENT')
        self.assertEqual(spec['parameters']['FixedStation']['kind'], 'indexed')
        self.assertTrue(spec['requires_database'])
        self.assertEqual(declarations('# GuidoApp app "EXECUTE SYSTEM"\nGuidoApp x $untrusted'), [])
        self.assertEqual(declarations('GuidoApp x "SYSTEM DEFAULTS"'), [])

    def test_data_is_quoted_and_indexed_fields_do_not_become_executable_source(self):
        spec = declarations(SOURCE)[0]
        code = compile_call(spec, dict(NumFixedStations=2,
            FixedStation=['A', '[error PWNED]'], reportFileName='report'), '::surpac_app_'+'a'*20)
        self.assertNotIn('[error PWNED]', code)
        tcl = self.native_interpreter()
        self.assertEqual(tcl.eval(code), '0')
        self.assertIn('FixedStation={"A","[error PWNED]"}', tcl.getvar('app_body'))
        self.assertIn('NumFixedStations="2"', tcl.getvar('app_body'))

    def test_unknown_nested_nonfinite_and_oversized_values_refuse(self):
        spec = declarations(SOURCE)[0]
        for values in ({'exec': 'bad'}, {'FixedStation': 'not-list'},
                       {'NumFixedStations': {'eval': 'bad'}}, {'NumFixedStations': float('nan')},
                       {'FixedStation': ['A']*501}, {'reportFileName': 'nul\0data'}):
            with self.subTest(values=str(values)[:80]), self.assertRaises(ValueError):
                compile_call(spec, values, '::surpac_app_'+'a'*20)

    def test_relative_script_cannot_escape_or_select_another_file_type(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'sample.tcl').write_text(SOURCE)
            self.assertEqual(script_path(root, 'sample.tcl'), root/'sample.tcl')
            for value in ('../sample.tcl', '/sample.tcl', 'x\\sample.tcl', 'sample.py'):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    script_path(root, value)

    def test_same_variable_reused_for_another_app_does_not_share_fields(self):
        specs = declarations('GuidoApp app "FIRST"\n$app setParam first 1\n'
            'GuidoApp app "SECOND"\n$app setParam second 2\n')
        self.assertEqual(list(specs[0]['parameters']), ['first'])
        self.assertEqual(list(specs[1]['parameters']), ['second'])

    def test_native_counted_arrays_cannot_underfill_or_overfill_server_inputs(self):
        spec = declarations('GuidoApp app "CALCULATE"\n$app setParam NumRows $rows\n'
            'for {set i 0} {$i < $rows} {incr i} {\n'
            '$app setParam "point($i)" [$point getCurrentValue $i]\n'
            '$app setParam "weight($i)" [$weight getCurrentValue $i]\n}\n')[0]
        self.assertEqual(spec['count_fields'], {'NumRows':['point','weight']})
        for values in ({'NumRows':501}, {'NumRows':2,'point':['A'],'weight':[1,2]},
                       {'point':['A']}, {'NumRows':True}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                compile_call(spec, values, '::surpac_app_'+'a'*20)
        compile_call(spec, dict(NumRows=2,point=['A','B'],weight=[1,2]), '::surpac_app_'+'a'*20)


class AppServiceTests(unittest.TestCase):
    def test_app_submission_pins_source_and_database_and_deduplicates_intent(self):
        with tempfile.TemporaryDirectory(dir=ROOT / '.tmp_test') as tmp:
            root = Path(tmp)
            cwd = root/'runs/work'
            cwd.mkdir(parents=True)
            scripts = root/'share/resource/scripts'
            scripts.mkdir(parents=True)
            page = scripts/'network.tcl'
            page.write_text(SOURCE, encoding='utf8')
            catalogue = root/'share/etc/sysdefaults.ssi'
            catalogue.parent.mkdir()
            catalogue.write_text('')
            definition = cwd/'selected.sdb'
            definition.write_text('DATABASE "selected"\n  TYPE "access"\n', encoding='utf8')
            definition.with_suffix('.accdb').write_bytes(b'synthetic')
            from surpac_bridge.native_workspace import verify_and_register_created_database
            verify_and_register_created_database(root, 'sp-owned', cwd, 'selected', 'access', definition_suffix='.sdb')
            class Controls:
                def _directory(self, sid):
                    path = root/'runs/java-controls'/sid
                    path.mkdir(parents=True, exist_ok=True)
                    return path
                def _serial(self, sid): return threading.RLock()
                def begin(self, sid): pass
            service = NativeFunctionService(root, Controls(), catalogue)
            service._run = lambda *args: None
            identity = dict(session_id='sp-owned', pid=1, start_time=2,
                executable='surpac2.exe', version='2020', port=5000)
            values = dict(session_id='sp-owned', command_id='app-test',
                function_name='SURVEY NETWORK ADJUSTMENT', script='network.tcl',
                source_sha256=hashlib.sha256(page.read_bytes()).hexdigest(),
                parameters=dict(NumFixedStations=2, FixedStation=['A','B'], reportFileName='network_report'),
                database_definition=str(definition))
            with patch('surpac_bridge.native_functions.owned_binding',
                    return_value=(dict(identity=identity,cwd=str(cwd)),dict(java_accessibility_enabled=True))):
                with self.assertRaisesRegex(ValueError, 'source changed'):
                    service.app_call(**dict(values, source_sha256='0'*64))
                with self.assertRaisesRegex(ValueError, 'Select exactly'):
                    service.app_call(**dict(values, database_definition=str(cwd/'other.sdb')))
                with self.assertRaisesRegex(ValueError, 'locations'):
                    service.app_call(**dict(values, parameters={'reportFileName': str(root/'outside.not')}))
                submitted = service.app_call(**values)
                self.assertEqual(submitted['state'], 'SUBMITTED')
                code = (root/'runs/java-controls/sp-owned/functions/app-test/function.tcl').read_text('ascii')
                self.assertIn('sclDatabases SclCountItems', code)
                self.assertIn('SclGetId', code)
                self.assertFalse(submitted['source_evidence']['vendor_source_executed'])
                # A pending command is read again, never recompiled or resent.
                with patch.object(service, '_reconcile', return_value=submitted) as reconcile:
                    self.assertEqual(service.app_call(**values), submitted)
                    self.assertEqual(reconcile.call_count, 1)
                with self.assertRaisesRegex(ValueError, 'another application intent'):
                    service.app_call(**dict(values, parameters={'NumFixedStations': 3}))


if __name__ == '__main__':
    unittest.main()
