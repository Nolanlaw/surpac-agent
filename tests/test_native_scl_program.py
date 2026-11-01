"""Run generated calls in a real Tcl interpreter; this is not Surpac acceptance."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from surpac_bridge.native_scl_program import compile_program

SOURCE = dict(document_id="Content/Surpac/scl/test.htm", source_sha256="a" * 64,
    text="SclCreateSwa SclSetValue SclSetValueByName SclGetId SclFail SclViewport getActive SclOpenDatabase SclFunction SclSetLogicalName SclSelectPoint")
NS = "::surpac_scl_" + "a" * 20


class SclProgramTests(unittest.TestCase):
    def setUp(self):
        self.cwd = ROOT / ".tmp_test"
        self.cwd.mkdir(exist_ok=True)

    def compile(self, program, sources=None):
        return compile_program(program, [SOURCE] if sources is None else sources, self.cwd, NS)

    def interpreter(self):
        try:
            import tkinter
        except ImportError:
            self.skipTest("Tcl interpreter is not installed")
        tcl = tkinter.Tcl()
        tcl.eval('''
namespace eval ::swa {}
proc SclCreateSwa {output name} {upvar #0 $output target; set target ::swa::swa.0; return 0}
proc ::swa::swa.0 {method args} {
    if {$method == "SclSetValue"} {set ::observed [lindex $args 1]; return 0}
    if {$method == "SclGetId"} {return synthetic_layer}
    error "Unknown test method"
}
proc SclFail {} {error {native failure; do not repeat}}
''')
        return tcl

    def test_literals_do_not_execute_substitutions_and_handles_work_within_one_program(self):
        dangerous = '引号"; set ::pwned 1; [error unexpected] $not_a_variable {literal}'
        program = [dict(id="create", command="SclCreateSwa", args=[{"out":"layer"}, "fixture"]),
            dict(id="set", receiver={"ref":"layer"}, method="SclSetValue", args=["d1", dangerous]),
            dict(id="read", receiver={"ref":"layer"}, method="SclGetId", args=[])]
        tcl = self.interpreter()
        result = json.loads(tcl.eval(self.compile(program)["script"]))
        self.assertEqual(result["program_state"], "SUCCEEDED")
        self.assertEqual(tcl.getvar("observed"), dangerous)
        self.assertEqual(tcl.eval("info exists ::pwned"), "0")
        self.assertEqual(bytes.fromhex(result["steps"][-1]["result"]["value_utf8_hex"]).decode(), "synthetic_layer")
        with self.assertRaises(ValueError):
            self.compile([dict(id="later", receiver={"ref":"layer"}, method="SclGetId")])

    def test_native_failure_stops_later_calls_and_preserves_partial_result(self):
        program = [dict(id="create", command="SclCreateSwa", args=[{"out":"layer"}, "fixture"]),
                   dict(id="fail", command="SclFail"),
                   dict(id="not_run", receiver={"ref":"layer"}, method="SclSetValue", args=["d1", "bad"])]
        tcl = self.interpreter()
        result = json.loads(tcl.eval(self.compile(program)["script"]))
        self.assertEqual(result["program_state"], "API_ERROR")
        self.assertEqual([s["id"] for s in result["steps"]], ["create", "fail"])
        self.assertTrue(result["steps"][1]["native_invoked"])
        self.assertEqual(tcl.eval("info exists ::observed"), "0")

    def test_ordinary_scalar_output_cannot_become_a_tcl_command_receiver(self):
        tcl = self.interpreter()
        tcl.eval('proc SclCreateSwa {output name} {upvar #0 $output target; set target exec; return 0}')
        result = json.loads(tcl.eval(self.compile([dict(id="create", command="SclCreateSwa", args=[{"out":"bad"}, "fixture"]),
            dict(id="reject", receiver={"ref":"bad"}, method="SclGetId")])["script"]))
        self.assertEqual(result["program_state"], "API_ERROR")
        self.assertFalse(result["steps"][-1]["native_invoked"])

    def test_undocumented_global_script_and_interactive_routes_are_rejected(self):
        for command in ("exec", "SclUnknown", "SclFunction", "SclSetLogicalName", "SclSelectPoint"):
            with self.subTest(command=command), self.assertRaises(ValueError):
                self.compile([dict(id="bad", command=command, args=[])])
        with self.assertRaises(ValueError):
            self.compile([dict(id="bad", receiver="SclViewport", method="SclGetId")])

    def test_documented_guido_script_body_is_not_a_data_only_api(self):
        source = dict(SOURCE, text=SOURCE["text"] + " SclCreateGuidoForm")
        with self.assertRaisesRegex(ValueError, "script/global/interactive"):
            self.compile([dict(id="form", command="SclCreateGuidoForm",
                               args=[{"out": "form"}, "GuidoForm f {}", "set x 1"])],
                         sources=[source])

    def test_paths_and_external_connections_cannot_escape_owned_cwd(self):
        for path in ("../source.mdb", "//server/file.mdb", "DSN=external", "https://example.com/data", str(ROOT.parent / "outside.mdb")):
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.compile([dict(id="open", command="SclOpenDatabase", args=[{"out":"db"}, path])])
        result = self.compile([dict(id="open", command="SclOpenDatabase", args=[{"out":"db"}, str(self.cwd / "db.ddb")])])
        self.assertTrue(result["requires_database"])

    def test_description_text_is_not_misclassified_as_a_file_path(self):
        program = [dict(id='create',command='SclCreateSwa',args=[{'out':'layer'},'fixture']),
                   dict(id='note',receiver={'ref':'layer'},method='SclSetValueByName',
                        args=['desc','Ratio 1 /2; source https://example.com/geology'])]
        self.assertIn('SclSetValueByName', self.compile(program)['called_names'])
        program[-1]['args']=['filename','C:/outside/input.str']
        with self.assertRaises(ValueError):
            self.compile(program)

    def test_shapes_nonfinite_identifiers_and_wrong_source_scope_are_rejected(self):
        for program in ([], [dict(id="x", command="SclFail", code="exec bad")],
                        [dict(id="x", command="SclFail", args=[float("inf")])],
                        [dict(id="x", command="SclFail"),dict(id="x", command="SclFail")],
                        [dict(id="bad;exec", command="SclFail")]):
            with self.subTest(program=program), self.assertRaises(ValueError):
                self.compile(program)
        with self.assertRaises(ValueError):
            self.compile([dict(id="x", command="SclFail")], [dict(SOURCE, document_id="Tutorials/script.tcl")])

    def test_output_truncation_is_explicit_and_bounded(self):
        tcl = self.interpreter()
        tcl.eval('proc SclFail {} {return [string repeat x 50000]}')
        result = json.loads(tcl.eval(self.compile([dict(id="large", command="SclFail")])["script"]))
        value = result["steps"][0]["result"]
        self.assertTrue(value["truncated"])
        self.assertEqual(len(value["value_utf8_hex"]), 8192)

    def test_shared_output_budget_stays_empty_after_exhaustion(self):
        tcl = self.interpreter()
        tcl.eval('proc SclFail {} {return [string repeat x 50000]}')
        program = [dict(id='large'+str(i),command='SclFail',store_result='out'+str(i)) for i in range(4)]
        result = json.loads(tcl.eval(self.compile(program)['script']))
        values = [step['result'] for step in result['steps']]
        values += [out['value'] for step in result['steps'] for out in step['outputs']]
        self.assertEqual(sum(len(v['value_utf8_hex']) for v in values),8192)
        self.assertTrue(all(v['truncated'] for v in values))
        self.assertEqual(values[-1]['value_utf8_hex'],'')

    def test_native_identity_expectation_stops_following_mutation(self):
        program = [dict(id="create", command="SclCreateSwa", args=[{"out":"layer"}, "fixture"]),
                   dict(id="identity", receiver={"ref":"layer"}, method="SclGetId", expect="another_layer"),
                   dict(id="not_run", receiver={"ref":"layer"}, method="SclSetValue", args=["d1", "bad"])]
        tcl = self.interpreter()
        result = json.loads(tcl.eval(self.compile(program)["script"]))
        self.assertEqual(result["program_state"], "API_ERROR")
        self.assertEqual([step["id"] for step in result["steps"]], ["create", "identity"])
        self.assertEqual(tcl.eval("info exists ::observed"), "0")

    def test_open_database_refuses_reused_connection_and_checks_returned_identity(self):
        program = [dict(id='open', command='SclOpenDatabase', args=[{'out': 'db'}, 'selected.ddb']),
                   dict(id='write', receiver={'ref': 'db'}, method='SclSetValue', args=['x', 1])]
        for count, actual_name, expected_invoked in [(1, 'selected', False), (0, 'wrong_database', True)]:
            with self.subTest(count=count, actual_name=actual_name):
                tcl = self.interpreter()
                tcl.eval('''namespace eval ::database {}
proc sclDatabases {method args} {return $::database_count}
proc SclOpenDatabase {output name} {set ::open_called 1; upvar #0 $output target; set target ::database::database.0; return 0}
proc ::database::database.0 {method args} {
 if {$method == "SclGetId"} {return $::actual_name}
 set ::wrong_write 1; return 0
}''')
                tcl.setvar('database_count', count)
                tcl.setvar('actual_name', actual_name)
                compiled = self.compile(program)
                self.assertEqual(compiled['database_open_guards'][0]['expected_database_id'], 'selected')
                result = json.loads(tcl.eval(compiled['script']))
                self.assertEqual(result['program_state'], 'API_ERROR')
                self.assertEqual(len(result['steps']), 1)
                self.assertEqual(result['steps'][0]['native_invoked'], expected_invoked)
                self.assertEqual(tcl.eval('info exists ::wrong_write'), '0')

    def test_open_matching_database_allows_following_calls(self):
        tcl = self.interpreter()
        tcl.eval('''namespace eval ::database {}
proc sclDatabases {method args} {return 0}
proc SclOpenDatabase {output name} {upvar #0 $output target; set target ::database::database.0; return 0}
proc ::database::database.0 {method args} {
 if {$method == "SclGetId"} {return SELECTED}
 set ::right_write 1; return 0
}''')
        result = json.loads(tcl.eval(self.compile([
            dict(id='open', command='SclOpenDatabase', args=[{'out':'db'}, 'selected.ddb']),
            dict(id='write', receiver={'ref':'db'}, method='SclSetValue', args=['x', 1])])['script']))
        self.assertEqual(result['program_state'], 'SUCCEEDED')
        self.assertEqual(tcl.getvar('right_write'), 1)


if __name__ == "__main__":
    unittest.main()
