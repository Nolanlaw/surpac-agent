"""Native kriging accepts attribute names shown by pinned DAE tutorials."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tools")]
from surpac_bridge.native_parameter_sources import extract_parameter_specs
from surpac_bridge.native_functions import declared_specs, body_for


class DynamicOrientationTests(unittest.TestCase):
    example = '''SclFunction "BM FILL OK" {
      frm20101={{azimuth1="dip_dir" plunge1="dip" dip1="0" co="0.1"}}
    }'''

    def render(self, values, example=None, function="BM FILL OK"):
        fields = {key: dict(format="double", low_bound=0, high_bound=360, max_length=20)
                  for key in ("azimuth1", "plunge1", "dip1", "co")}
        catalog = {function: {"frm20101": list(fields)}}
        definitions = {"frm20101": dict(literal_parameters_available=True, fields=fields, tables={})}
        documented = extract_parameter_specs(example, function) if example else None
        specs = declared_specs(catalog[function], definitions, documented)
        return body_for(function, {"frm20101": values}, catalog, parameter_specs=specs, mode="apply")

    def test_exact_native_example_admits_another_literal_attribute_name(self):
        text = self.render({"azimuth1": "local_bng", "plunge1": "local_dip", "dip1": 0}, self.example)
        self.assertIn('azimuth1="local_bng"', text)
        self.assertIn('plunge1="local_dip"', text)

    def test_no_example_or_numeric_only_example_keeps_numeric_contract(self):
        for example in (None, self.example.replace('"dip_dir"', '"20"')):
            with self.assertRaisesRegex(ValueError, "numeric"):
                self.render({"azimuth1": "local_bng"}, example)
        with self.assertRaisesRegex(ValueError, "numeric"):
            self.render({"dip1": "local_tilt"}, self.example)

    def test_numeric_bounds_and_finiteness_still_apply(self):
        for value in (-1, 361, float("inf"), float("nan"), "NaN", "Infinity"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.render({"azimuth1": value}, self.example)

    def test_expression_and_script_text_are_not_attribute_names(self):
        for value in ("a+b", "$axis", "a;exit", "[exit]", "a b", "../path", "a" * 33):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.render({"azimuth1": value}, self.example)

    def test_other_numeric_fields_and_other_commands_are_not_relaxed(self):
        with self.assertRaisesRegex(ValueError, "numeric"):
            self.render({"co": "local_sill"}, self.example.replace('co="0.1"', 'co="sill_field"'))
        with self.assertRaisesRegex(ValueError, "numeric"):
            self.render({"azimuth1": "local_bng"}, self.example.replace("BM FILL OK", "OTHER"), "OTHER")

    def test_another_function_example_does_not_admit_a_field(self):
        wrong = self.example + '\nSclFunction "OTHER" {frm20101={{dip1="local_tilt"}}}'
        with self.assertRaisesRegex(ValueError, "numeric"):
            self.render({"dip1": "local_tilt"}, wrong)

    def test_native_form_level_action_policy_is_not_an_instance(self):
        example = '''SclFunction "BM FILL OK" {
          frm20101={_action="display" {azimuth1="dip_dir" co="0.1"} _action=display}
        }'''
        self.assertIn('azimuth1="local_bng"', self.render({"azimuth1": "local_bng"}, example))
        for value in ('_action="$unknown"', '_missing="display"', 'extra="ignored"'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                extract_parameter_specs(example.replace('_action=display}', value + '}'), 'BM FILL OK')


if __name__ == "__main__":
    unittest.main()
