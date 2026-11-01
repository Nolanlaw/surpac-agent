"""Record discovery must not turn comments, labels or dynamic names into inputs."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from surpac_bridge.native_form_records import parse_legacy_record_fields
from surpac_bridge.native_parameters import render_body
from surpac_bridge.native_functions import declared_specs

SOURCE = '''
proc startup {f} {
 set n [$f numberInputFields "columns"]
 for {set i 0} {$i < $n} {incr i} {
  set v [$f readInputField "columns($i).width"]
 }
}
proc finish {f} {
 foreach j $tabs {
  $f writeOutputField "columns($j).width" [$width getCurrentValue]
  switch -exact $type {
   "Depths" {$f writeOutputField "columns($j).opt1_field" Left}
   "Description" {$f writeOutputField "columns($j).opt2_field" Top}
  }
 }
 $f writeOutputField "GuidoTableRowCounter.columns" 3
}
'''


class RecordsTests(unittest.TestCase):
    def test_registered_wildcard_authorizes_only_its_exact_record_leaves(self):
        known = {"frm01104": ["holes.*.hole"]}
        specs = declared_specs(known, {})
        body = render_body(known, {"frm01104": {"holes": {"records": [{"hole": "DH01"}]}}},
                           parameter_specs=specs, mode="apply")
        self.assertIn('holes={{hole="DH01"}}', body)
        with self.assertRaises(ValueError):
            render_body(known, {"frm01104": {"holes": {"records": [{"filename": "x"}]}}},
                        parameter_specs=specs, mode="apply")

    def test_callback_records_become_literal_native_data(self):
        contract = parse_legacy_record_fields(SOURCE)
        self.assertEqual(set(contract["columns"]["record_fields"]),
                         {"width", "opt1_field", "opt2_field"})
        rendered = render_body({"frm01": []}, {"frm01": {"columns": {
            "records": [{"width": 2, "opt1_field": "Left", "opt2_field": "Top"}]}}},
            parameter_specs={"forms": {"frm01": contract}}, mode="apply")
        self.assertIn('columns={{opt1_field="Left" opt2_field="Top" width="2"}}', rendered)

    def test_comments_continued_comments_and_data_are_not_declarations(self):
        bait = '# proc a {} {\\\n $f writeOutputField "columns($i).bad" 1\n'
        bait += 'set label {$f writeOutputField "columns($i).bait" 1}\n'
        bait += 'puts "$f writeOutputField \\"columns($i).bad2\\" 1"\n'
        self.assertEqual(
            parse_legacy_record_fields(bait + SOURCE)["columns"]["record_fields"],
            parse_legacy_record_fields(SOURCE)["columns"]["record_fields"])

    def test_dynamic_leaf_or_command_index_never_authorizes_a_field(self):
        invalid = SOURCE.replace('"columns($j).width"', '"columns([exec x]).pwn"')
        invalid += '\n$f writeOutputField "columns($i).opt$number" 3\n'
        fields = parse_legacy_record_fields(invalid)["columns"]["record_fields"]
        self.assertNotIn("pwn", fields)
        self.assertNotIn("opt$number", fields)
        with self.assertRaisesRegex(ValueError, "match"):
            render_body({"frm01": []}, {"frm01": {"columns": {
                "records": [{"pwn": 1}]}}}, parameter_specs={"forms": {
                    "frm01": parse_legacy_record_fields(invalid)}}, mode="apply")

    def test_counter_and_input_witnesses_are_required(self):
        self.assertEqual(parse_legacy_record_fields(SOURCE.replace(
            ' $f writeOutputField "GuidoTableRowCounter.columns" 3', '')), {})
        self.assertEqual(parse_legacy_record_fields(SOURCE.replace(
            ' set n [$f numberInputFields "columns"]', '')), {})
        integer = SOURCE.replace("columns($i).width", "columns(0).width")
        self.assertIn("columns", parse_legacy_record_fields(integer))

    def test_malformed_or_oversized_source_refuses(self):
        for bad in (SOURCE + "\nproc bad {} {", "x" * 1_000_001):
            with self.subTest(size=len(bad)), self.assertRaises(ValueError):
                parse_legacy_record_fields(bad)


if __name__ == "__main__":
    unittest.main()
