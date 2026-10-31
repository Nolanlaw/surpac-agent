"""Official range syntax remains literal data in native form/table arguments."""
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from surpac_bridge.native_form_definitions import parse_guido_form
from surpac_bridge.native_parameters import render_body, validate_declared_scalar


class NativeRangeFields(unittest.TestCase):
    def test_official_numeric_range_examples(self):
        for value in ("7", "1,8", "1,10,2", "150,120,-10", "4200;4225", "1,5;23", "0;0.25;1,4,0.5", "@pitcrests"):
            with self.subTest(value=value):
                self.assertEqual(validate_declared_scalar(value, {"format": "range"}), value)

    def test_invalid_ranges_and_executable_text_are_refused(self):
        for value in ("0,1,2,3,4", "1,4,0", "1;;2", "nan", "1e999", "1;puts x", "1;[exec bad]", '1";2', "1\n2", "1;$x", "1;{2}", "@../elsewhere", "@folder/other"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_declared_scalar(value, {"format": "range"})
        with self.assertRaises(ValueError):
            validate_declared_scalar("1;2", {"format": "none"})
        with self.assertRaises(ValueError):
            validate_declared_scalar("1;" * 65 + "2", {"format": "range"})

    def test_range_in_table_is_quoted_and_not_a_command(self):
        schema = {"forms": {"report": {"cutoffs": {"columns": ["range"],
                  "column_definitions": {"range": {"format": "range"}}}}}}
        body = render_body({}, {"report": {"cutoffs": {"columns": ["range"], "rows": [["0;1;2,4,1"]]}}}, parameter_specs=schema, mode="apply")
        self.assertIn('cutoffs=table {range} {{"0;1;2,4,1"}}', body)

    def test_only_explicit_nullable_enum_accepts_empty(self):
        parsed = parse_guido_form('''GuidoForm swath {
GuidoTable fields {
GuidoComboBox weight { -null true -value_in D1 D2 }
GuidoComboBox grade { -null false -value_in D1 D2 }
}
}''')
        columns = parsed["tables"]["fields"]["columns"]
        self.assertIs(columns["weight"]["null"], True)
        self.assertEqual(validate_declared_scalar("", columns["weight"]), "")
        for definition in (columns["grade"], {"values": ["D1", "D2"]}):
            with self.assertRaises(ValueError):
                validate_declared_scalar("", definition)
