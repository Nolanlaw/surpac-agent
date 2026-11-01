"""A plot must stay in the owned native process and restore its setting on error."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from surpac_bridge.native_functions import NativeFunctionService
from surpac_bridge.native_workspace import data_name


class PlotContextTests(unittest.TestCase):
    def run_macro(self, failure=False):
        import tkinter
        with tempfile.TemporaryDirectory() as tmp:
            record = dict(session_id="sp-test", command_id="plot",
                function_name="RECALL ANY FILE", catalog_sha256="a" * 64,
                owned_cwd=os.getcwd(), intent=dict(parameters={"file": "saved.dwf"}))
            script = NativeFunctionService._macro(Path(tmp), record, 'file="saved.dwf"')
            tcl = tkinter.Tcl()
            tcl.eval('set ::plot_editor prior_editor; proc SclSystemOption {op name args} {'
                     'if {$op eq "get"} {return $::plot_editor}; '
                     'set ::plot_editor [lindex $args 0]}')
            tcl.eval('proc SclFunction {name body} {'
                     'set ::editor_during_call $::plot_editor; ' +
                     ('error {native plot failed}' if failure else 'return 0') + '}')
            tcl.eval(script)
            self.assertEqual(tcl.getvar("editor_during_call"), "surpac")
            self.assertEqual(tcl.getvar("plot_editor"), "prior_editor")
            return json.loads((Path(tmp) / "native-result.json").read_text("utf8"))

    def test_success_stays_native_then_restores(self):
        self.assertEqual(self.run_macro()["catch_code"], 0)

    def test_failure_restores_and_is_not_reported_as_success(self):
        result = self.run_macro(failure=True)
        self.assertEqual(result["catch_code"], 1)
        self.assertEqual(bytes.fromhex(result["result_utf8_hex"]).decode(), "native plot failed")

    def test_only_native_data_extensions_are_staged(self):
        for name in ("model.swa", "saved.lpf", "saved.dwf"):
            self.assertEqual(data_name(name), name)
        for name in ("saved.tcl", "../saved.lpf", "saved.exe"):
            with self.assertRaises(ValueError):
                data_name(name)


if __name__ == "__main__":
    unittest.main()
