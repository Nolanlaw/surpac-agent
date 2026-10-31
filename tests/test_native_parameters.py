"""Literal body behavior against independently written native parameter examples."""
from pathlib import Path
import sys
import tkinter
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from surpac_bridge.native_parameters import render_body


class NativeParametersTests(unittest.TestCase):
    def test_declared_enum_machine_values_are_not_truncated_by_editor_length(self):
        from surpac_bridge.native_parameters import validate_declared_scalar
        declaration = dict(kind="enum", values=["by height", "to elevation"], max_length=2)
        self.assertEqual(validate_declared_scalar("by height", declaration), "by height")
        with self.assertRaises(ValueError):
            validate_declared_scalar("by", declaration)
        with self.assertRaises(ValueError):
            validate_declared_scalar("too long", dict(kind="field", max_length=2))

    def test_unlisted_later_forms_display_instead_of_native_default_cancel(self):
        # FILTER STRINGS has a second criteria form absent from sysdefaults.
        # In SclFunction, an unspecified form otherwise applies defaults and
        # cancels on missing values before the Agent can observe it.
        body = render_body({"frm00122": ["inloc"]},
                           {"frm00122": {"inloc": "input"}}, mode="apply")
        defaults = body.split("frm00122=", 1)[0]
        self.assertIn('_action="display"', defaults)
        self.assertIn('_error="display"', defaults)
        self.assertIn('_missing="display"', defaults)
        self.assertIn('frm00122={{_action="apply"', body)

    def test_legacy_fields_and_explicit_repeated_apply_preserve_order(self):
        known = {"frm00042": ["num_files"], "frm00043": ["inloc"]}
        legacy = render_body(known, {"frm00042": {"num_files": 2}})
        fallback = '_action="display"\n_error="display"\n_missing="display"\n'
        self.assertEqual(legacy, fallback + 'frm00042={{_action="display" _error="display" _missing="display" num_files="2"}}\n'
                         'frm00043={{_action="display" _error="display" _missing="display"}}')
        body = render_body(known, {"frm00043": [{"inloc": "one"}, {"inloc": "two"}]}, mode="apply")
        self.assertEqual(body, fallback + 'frm00042={{_action="display" _error="display" _missing="display"}}\n'
                         'frm00043={{_action="apply" _error="display" _missing="display" inloc="one"} '
                         '{_action="apply" _error="display" _missing="display" inloc="two"}}')

    def test_coordinate_and_nested_tables_are_literal_native_data(self):
        specs = {"parameters": {"points": {"columns": ["x", "y", "z"]}},
                 "forms": {"frm00123": {"labels": {"columns": ["name", "value"]}}}}
        body = render_body({}, {"frm00123": {"labels": {"columns": ["name", "value"], "rows": [["alpha beta", 7]]}}},
                           parameters={"points": {"columns": ["x", "y", "z"], "rows": [[10, 20, 30], [11, 22, 33]]}},
                           parameter_specs=specs, mode="apply")
        self.assertIn('points=table {x y z} {{"10" "20" "30"} {"11" "22" "33"}}', body)
        self.assertIn('labels=table {name value} {{"alpha beta" "7"}}', body)
        tcl = tkinter.Tcl()
        self.assertEqual(tcl.splitlist(tcl.splitlist('{"alpha beta" "7"}')[0]), ("alpha beta", "7"))
        tcl.setvar("body", body)
        self.assertEqual(tcl.getvar("body"), body)

    def test_unknown_malformed_nonfinite_or_executable_data_are_refused(self):
        spec = {"parameters": {"points": {"columns": ["x", "y"]}}}
        invalid = [
            {"columns": ["y", "x"], "rows": [[1, 2]]},
            {"columns": ["x", "y"], "rows": [[1]]},
            {"columns": ["x", "y"], "rows": [[True, 2]]},
            {"columns": ["x", "y"], "rows": [[float("nan"), 2]]},
            {"columns": ["x", "y"], "rows": [["[exec anything]", 2]]},
            {"columns": ["x", "y"], "rows": [["a\"; puts wrong", 2]]},
        ]
        for table in invalid:
            with self.subTest(table=table), self.assertRaises(ValueError):
                render_body({}, parameters={"points": table}, parameter_specs=spec)
        with self.assertRaises(ValueError):
            render_body({}, parameters={"points": {"columns": ["x", "y"], "rows": [[1, 2]]}})
        with self.assertRaises(ValueError):
            render_body({"frm00001": ["file"]}, {"frm00001": []})
        with self.assertRaises(ValueError):
            render_body({"frm00001": ["file"]}, {"frm00001": {"_action": "apply"}})


if __name__ == "__main__":
    unittest.main()
