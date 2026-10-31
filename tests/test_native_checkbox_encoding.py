"""Legacy GUIDO macro checkboxes use Y/N, unlike JSON booleans."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tools")]
from surpac_bridge.native_parameters import validate_declared_scalar, render_body


class LegacyCheckboxTests(unittest.TestCase):
    def test_json_boolean_and_numeric_values_use_native_macro_encoding(self):
        for value, expected in ((False, "N"), (True, "Y"), (0, "N"), (1, "Y"),
                                ("false", "N"), ("true", "Y"), ("0", "N"), ("1", "Y")):
            with self.subTest(value=value):
                self.assertEqual(validate_declared_scalar(value, {"kind": "checkbox"}), expected)

    def test_recorded_native_values_are_accepted_without_changing_meaning(self):
        for value, expected in (("N", "N"), ("Y", "Y"), ("n", "N"), ("y", "Y")):
            with self.subTest(value=value):
                self.assertEqual(validate_declared_scalar(value, {"kind": "checkbox"}), expected)

    def test_ambiguous_or_executable_values_still_fail_before_native(self):
        for value in (2, -1, .5, "maybe", "yes [exec invalid]", {}, None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_declared_scalar(value, {"kind": "checkbox"})

    def test_native_choice_validation_uses_the_serialized_value(self):
        self.assertEqual(validate_declared_scalar(False, {"kind": "checkbox", "values": ["Y", "N"]}), "N")

    def test_conversion_is_limited_to_declared_checkboxes(self):
        self.assertEqual(validate_declared_scalar(0, {"format": "integer"}), "0")
        self.assertEqual(validate_declared_scalar("false", {}), "false")
        with self.assertRaises(ValueError):
            validate_declared_scalar(False, {})

    def test_rendered_legacy_form_matches_recorded_macro_boolean_tokens(self):
        specs = {"forms": {"frm20460": {
            "display_report": {"kind": "scalar", "metadata": {"kind": "checkbox"}},
            "cross_variogram": {"kind": "scalar", "metadata": {"kind": "checkbox"}}}}}
        body = render_body({"frm20460": ["display_report", "cross_variogram"]},
                           {"frm20460": {"display_report": False, "cross_variogram": 0}},
                           parameter_specs=specs, mode="apply")
        self.assertIn('display_report="N"', body)
        self.assertIn('cross_variogram="N"', body)


if __name__ == "__main__":
    unittest.main()
