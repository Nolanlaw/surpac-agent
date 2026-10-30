"""Literal input declarations must survive unrelated form callbacks."""
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tools")]
from surpac_bridge.native_form_definitions import parse_guido_form
from surpac_bridge.native_functions import declared_forms, declared_specs, body_for


FORM = '''GuidoForm frm20080 {
proc initialise {} {
    GuidoField not_a_field { -format double }
    return [exec must_not_run]
}
set initialised 0
-label "Search Parameters"
GuidoTabbedPane tabs {
    GuidoPanel standard {
        -label "Standard"
        GuidoField majordist { -format double -low_bound 0 }
        GuidoBMAttributeBrowser axis_1 { -label "Bearing" -format none }
    }
}
GuidoButton visualiser {
    -action {if {1} {GuidoField not_an_input {-format double}}}
}
GuidoField minsamples { -format integer -low_bound 1 }
}'''


class DynamicFormTests(unittest.TestCase):
    def test_proc_and_tabs_leave_only_literal_input_fields(self):
        result = parse_guido_form(FORM, "frm20080")
        self.assertEqual(set(result["fields"]), {"majordist", "axis_1", "minsamples"})
        self.assertEqual(result["fields"]["majordist"]["label"], "Standard")
        self.assertEqual(result["fields"]["axis_1"]["widget"], "GuidoBMAttributeBrowser")
        self.assertFalse(result["complete"])

    def test_braced_nested_callback_does_not_close_parent_early(self):
        result = parse_guido_form('''GuidoForm frm7 {
-action initial {if {1} {set unused {a b}}}
GuidoField later { -format integer -default 3 }
}''', "frm7")
        self.assertEqual(set(result["fields"]), {"later"})
        self.assertEqual(result["fields"]["later"]["default"], 3)

    def test_unknown_widget_content_is_not_a_declaration_container(self):
        result = parse_guido_form('''GuidoForm frm7 {
GuidoUnknown custom { GuidoField hidden { -format integer } }
GuidoField visible { -format integer }
}''', "frm7")
        self.assertEqual(set(result["fields"]), {"visible"})

    def test_known_literal_fields_usable_when_other_callbacks_are_dynamic(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "20080.tcl").write_text(FORM, encoding="utf8")
            functions = {"BM FILL OK": {"frm20080": []}}
            definitions, _ = declared_forms(functions, directory)
            self.assertTrue(definitions["frm20080"]["literal_parameters_available"])
            self.assertEqual(set(functions["BM FILL OK"]["frm20080"]),
                             {"majordist", "axis_1", "minsamples"})
            specs = declared_specs(functions["BM FILL OK"], definitions)
            body = body_for("BM FILL OK",
                            {"frm20080": {"axis_1": "37.5", "majordist": 100, "minsamples": 4}}, functions,
                            parameter_specs=specs, mode="apply")
            self.assertIn("axis_1", body)
            self.assertNotIn("not_a_field", body)


if __name__ == "__main__":
    unittest.main()
