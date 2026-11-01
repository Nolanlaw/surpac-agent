"""Conditional file preflight follows explicit vendor declarations, not defaults."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from surpac_bridge.native_form_definitions import parse_guido_form
from surpac_bridge.native_parameters import render_body


SOURCE = '''GuidoForm frmConditional {
  GuidoComboBox mode {
    -values {P B}
    -default P
  }
  GuidoFileBrowserField input_file { -null false }
  GuidoPanel previous {
    GuidoFileBrowserField previous_file { -null false }
    -dependency {"[ $mode getCurrentValue]" == "B"}
  }
}'''


def render(source, values):
    parsed = parse_guido_form(source)
    definitions = {name: dict(kind="scalar", metadata=metadata)
                   for name, metadata in parsed["fields"].items()}
    return render_body({parsed["form_id"]: list(definitions)},
                       {parsed["form_id"]: values},
                       parameter_specs={"forms": {parsed["form_id"]: definitions}}, mode="apply")


class ConditionalFileTests(unittest.TestCase):
    def test_explicit_inactive_branch_omits_previous_file(self):
        body = render(SOURCE, dict(mode="P", input_file="copy.str"))
        self.assertIn('mode="P"', body)
        self.assertNotIn('previous_file=', body)

    def test_active_branch_requires_previous_file(self):
        with self.assertRaisesRegex(ValueError, "previous_file"):
            render(SOURCE, dict(mode="B", input_file="copy.str"))
        self.assertIn('previous_file="old.str"',
                      render(SOURCE, dict(mode="B", input_file="copy.str", previous_file="old.str")))

    def test_omitted_controller_does_not_use_installed_default(self):
        with self.assertRaisesRegex(ValueError, "previous_file"):
            render(SOURCE, dict(input_file="copy.str"))

    def test_invalid_controller_cannot_suppress_file(self):
        with self.assertRaisesRegex(ValueError, "declared machine choices"):
            render(SOURCE, dict(mode="wrong", input_file="copy.str"))

    def test_unrelated_file_stays_required(self):
        with self.assertRaisesRegex(ValueError, "input_file"):
            render(SOURCE, dict(mode="P"))

    def test_compound_and_executable_conditions_stay_strict(self):
        for expression in ('"[$mode getCurrentValue]" == "B" || 1',
                           '"[$mode getCurrentValue]" == "B"; puts wrong',
                           '"[$mode getCurrentValue]" == "[exec wrong]"', '0'):
            with self.subTest(expression=expression), self.assertRaisesRegex(ValueError, "previous_file"):
                source = SOURCE.replace('"[ $mode getCurrentValue]" == "B"', expression)
                render(source, dict(mode="P", input_file="copy.str"))

    def test_leaf_and_nested_dependencies_are_inherited(self):
        source = SOURCE.replace('GuidoPanel previous {', '''GuidoPanel previous {
          GuidoPanel nested { -dependency {"[$mode getCurrentValue]" != "P"}''')
        source = source.replace('  }\n}', '  }\n  }\n}')
        parsed = parse_guido_form(source)
        self.assertEqual(len(parsed["fields"]["previous_file"]["active_when"]), 2)
        render(source, dict(mode="P", input_file="copy.str"))
        with self.assertRaisesRegex(ValueError, "previous_file"):
            render(source, dict(mode="B", input_file="copy.str"))

    def test_checkbox_uses_declared_machine_values(self):
        source = SOURCE.replace('GuidoComboBox mode {\n    -values {P B}\n    -default P\n  }',
                                'GuidoCheckBox mode { -selected_value Yes\n -unselected_value No }')
        source = source.replace('== "B"', '== "Yes"')
        render(source, dict(mode=False, input_file="copy.str"))
        with self.assertRaisesRegex(ValueError, "previous_file"):
            render(source, dict(mode=True, input_file="copy.str"))

    def test_dependency_cycles_remain_unknown(self):
        source = SOURCE.replace('    -default P',
                               '    -default P\n    -dependency {"[$other getCurrentValue]" == "P"}')
        source = source.replace('  GuidoFileBrowserField input_file', '''  GuidoComboBox other {
            -values {P B}
            -dependency {"[$mode getCurrentValue]" == "P"}
          }
          GuidoFileBrowserField input_file''')
        with self.assertRaisesRegex(ValueError, "previous_file"):
            render(source, dict(mode="P", other="P", input_file="copy.str"))


if __name__ == "__main__":
    unittest.main()
