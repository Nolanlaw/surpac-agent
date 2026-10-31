"""Literal native browser and slider inputs, with opaque callbacks retained."""
import sys
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from surpac_bridge.native_form_definitions import parse_guido_form
from surpac_bridge.native_parameters import validate_declared_scalar


class ExtendedNativeInputs(unittest.TestCase):
    def test_checkbox_machine_tokens_come_from_the_literal_declaration(self):
        parsed = parse_guido_form('''GuidoForm report {
GuidoCheckBox chart { -selected_value Yes -unselected_value No -default No }
GuidoTable options { GuidoCheckBox enabled { -selected_value enabled -unselected_value disabled } }
}''')
        field = parsed['fields']['chart']
        self.assertEqual(field['selected_value'], 'Yes')
        self.assertEqual(field['unselected_value'], 'No')
        self.assertEqual(validate_declared_scalar('Yes', field), 'Yes')
        self.assertEqual(validate_declared_scalar('N', field), 'No')
        self.assertEqual(validate_declared_scalar(1, field), 'Yes')
        column = parsed['tables']['options']['columns']['enabled']
        self.assertEqual(validate_declared_scalar('disabled', column), 'disabled')
        with self.assertRaises(ValueError):
            validate_declared_scalar('arbitrary', field)

    def test_runtime_browsers_keep_literal_constraints_without_inventing_choices(self):
        widgets = (
            "GuidoColumnValueBrowser", "GuidoDatabaseTableBrowser", "GuidoTableFieldBrowser",
            "GuidoColourBrowserField", "GuidoSymbolBrowserField", "GuidoFontNameBrowser",
        )
        for widget in widgets:
            with self.subTest(widget=widget):
                text = f'''GuidoForm frm12345 {{
{widget} value {{
-label "Native value"
-format none
-max_length 32
-null false
-database_handle $runtimeHandle
-validation {{[validateChoice $value]}}
}}
}}'''
                form = parse_guido_form(text, expected_form_id="frm12345")
                self.assertIn("value", form["fields"])
                field = form["fields"]["value"]
                self.assertEqual(field["widget"], widget)
                self.assertEqual(field["kind"], "field")
                self.assertEqual(field["max_length"], 32)
                self.assertNotIn("values", field)
                self.assertTrue(any(x["type"] == "dynamic_option" for x in form["unsupported"]))
                self.assertFalse(form["complete"])

    def test_literal_browser_enumeration_uses_only_declared_machine_values(self):
        form = parse_guido_form('''GuidoForm frm12345 {
GuidoColourBrowserField colour {
-values 1 2 3
-strings Red Green Blue
}
}''', expected_form_id="frm12345")
        field = form["fields"]["colour"]
        self.assertEqual(field["values"], ["1", "2", "3"])
        self.assertEqual(field["labels"], ["Red", "Green", "Blue"])

    def test_slider_has_native_numeric_bounds_and_keeps_dynamic_dependency_opaque(self):
        form = parse_guido_form('''GuidoForm frm12345 {
GuidoSlider transparency {
-minimum 0.0
-maximum 10.0
-increment 1.0
-dependency {"[$enabled getCurrentValue]" == "Y"}
}
}''', expected_form_id="frm12345")
        field = form["fields"]["transparency"]
        self.assertEqual(field["format"], "double")
        self.assertEqual(field["low_bound"], 0.0)
        self.assertEqual(field["high_bound"], 10.0)
        self.assertEqual(field["increment"], 1.0)
        validate_declared_scalar(5, field)
        with self.assertRaises(ValueError):
            validate_declared_scalar(11, field)

    def test_buttons_and_unproven_display_text_are_not_promoted_to_inputs(self):
        form = parse_guido_form('''GuidoForm frm12345 {
GuidoButton run { -command {doSomething} }
GuidoTextArea status { -format none }
GuidoUnknown future { GuidoField fake { -default unsafe } }
}''', expected_form_id="frm12345")
        self.assertEqual(form["fields"], {})
        self.assertTrue(form["unsupported"])


if __name__ == "__main__":
    unittest.main()
class CallbackContainerTests(unittest.TestCase):
    def test_tcl_bare_word_quotes_and_escaped_punctuation_do_not_break_later_fields(self):
        parsed = parse_guido_form(r'''GuidoForm frm12345 {
GuidoFileBrowserField report {
 -tip DTM_REPORT"
 -format none
}
GuidoComboBox qualifier {
 -value_in None \" , T ! \\ # \$ % & ' ( ) / : \; < = > ? @ \[ \] ^ _ ` \{ \} ~
 -dependency {"[$enabled getCurrentValue]" == "Y"}
}
GuidoField later { -format integer }
}''', expected_form_id="frm12345")
        self.assertEqual(set(parsed["fields"]), {"report", "qualifier", "later"})
        self.assertEqual(parsed["fields"]["report"]["tip"], 'DTM_REPORT"')

    def test_continued_comments_do_not_expose_fake_fields(self):
        parsed = parse_guido_form('GuidoForm frm12345 {\n# comment \\\nGuidoField fake { -format double }\nGuidoField real { -format integer }\n}', expected_form_id="frm12345")
        self.assertEqual(set(parsed["fields"]), {"real"})

    def test_callbacks_cannot_end_radio_or_table_or_hide_later_siblings(self):
        from surpac_bridge.native_form_definitions import parse_guido_form
        parsed = parse_guido_form('''GuidoForm NamedDesign {
 GuidoButtonGroupPanel method {
  -action initial {[if {$enabled} {GuidoField injected { -format double }}]}
  GuidoRadioButton fixed { -caption "Fixed values" -selected_value "fixed values" }
  GuidoRadioButton model { -caption "Block model" -selected_value "block model" }
 }
 GuidoTable benches {
  -action valueChanged {[if {$enabled} {GuidoField fake { -format double }}]}
  GuidoField height { -format double -low_bound 0.1 -high_bound 50 }
  GuidoComboBox method { -value_in "by height" "to elevation" }
 }
 GuidoField later { -format integer }
}''', expected_form_id="NamedDesign")
        self.assertEqual(parsed["fields"]["method"]["values"], ["fixed values", "block model"])
        self.assertIn("later", parsed["fields"])
        self.assertNotIn("injected", parsed["fields"])
        self.assertNotIn("fake", parsed["fields"])
        self.assertEqual(list(parsed["tables"]["benches"]["columns"]), ["height", "method"])
        self.assertEqual(parsed["tables"]["benches"]["columns"]["height"]["low_bound"], 0.1)
        self.assertEqual(parsed["tables"]["benches"]["columns"]["height"]["high_bound"], 50)
        self.assertEqual(parsed["tables"]["benches"]["columns"]["method"]["values"], ["by height", "to elevation"])
        self.assertTrue(any(x["type"] == "dynamic_option" for x in parsed["unsupported"]))

