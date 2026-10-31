"""Source-bound parameter definitions, using real local help indexing."""
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from surpac_bridge.help_library import HelpLibrary
from surpac_bridge.native_parameter_sources import extract_parameter_specs, load_parameter_specs, load_command_source


EXAMPLE = '''
SclFunction "DRAW SAMPLE" {
  sample_points=table {wx wy x y z} {
    {"0" "0" "10" "20" "30"}
  }
  label="example"
  frm00123={{
    location="owned"
    values=table {name value} {{"one" "1"}}
  } {
    location="other"
    values=table {name value} {{"two" "2"}}
  }}
}
SclFunction "OTHER COMMAND" { ignored=table {wrong} {{"x"}} }
'''


class ParameterSourcesTests(unittest.TestCase):
    def test_official_function_name_and_chooser_passages_admit_only_exact_literal_command(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            help_root = root / 'help'
            help_root.mkdir()
            page = help_root / 'command.htm'
            library = HelpLibrary(root, help_root, version='Surpac 2020')
            for text in ('Function Name:\nNEW GEOMETRY TOOL',
                         'In the Function Chooser , type NEW GEOMETRY TOOL (NGT), and press ENTER.',
                         'In the Function Chooser , type NEW GEOMETRY TOOL and press ENTER, then continue.',
                         'In the Function Chooser , type NEW GEOMETRY TOOL, and press ENTER.',
                         'In the Function Chooser, enter NEW GEOMETRY TOOL , and press RETURN.'):
                page.write_text('<html><title>Native tool</title><pre>'+text+'</pre></html>', encoding='utf8')
                library.build_index()
                source = dict(document_id='command.htm', source_sha256=hashlib.sha256(page.read_bytes()).hexdigest())
                proof = load_command_source(root, 'NEW GEOMETRY TOOL', source, library=library)
                self.assertEqual(proof['function_name'], 'NEW GEOMETRY TOOL')
                self.assertEqual(proof['source_sha256'], source['source_sha256'])
                with self.assertRaisesRegex(ValueError, 'exact|documented'):
                    load_command_source(root, 'NEW GEOMETRY', source, library=library)

    def test_prose_negation_or_injected_source_cannot_grant_command_authority(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            help_root = root / 'help'
            help_root.mkdir()
            page = help_root / 'command.htm'
            library = HelpLibrary(root, help_root, version='Surpac 2020')
            for text in ('Do not run NEW GEOMETRY TOOL.',
                         'Do not use Function Name: NEW GEOMETRY TOOL',
                         '# In the Function Chooser , type NEW GEOMETRY TOOL and press ENTER',
                         'In the Function Chooser , type NEW GEOMETRY TOOL; EXIT and press ENTER'):
                page.write_text('<html><title>Tool</title><pre>'+text+'</pre></html>', encoding='utf8')
                library.build_index()
                source = dict(document_id='command.htm', source_sha256=hashlib.sha256(page.read_bytes()).hexdigest())
                with self.assertRaises(ValueError):
                    load_command_source(root, 'NEW GEOMETRY TOOL', source, library=library)

    def test_exact_function_separates_top_level_nested_and_repeated_fields(self):
        self.assertEqual(extract_parameter_specs(EXAMPLE, "DRAW SAMPLE"), {
            "parameters": {"sample_points": {"columns": ["wx", "wy", "x", "y", "z"]}, "label": "scalar"},
            "forms": {"frm00123": {"location": "scalar", "values": {"columns": ["name", "value"]}}},
        })

    def test_conflicting_columns_and_another_function_are_not_silently_accepted(self):
        conflict = EXAMPLE + '\nSclFunction "DRAW SAMPLE" {sample_points=table {x z y} {{1 2 3}}}'
        with self.assertRaisesRegex(ValueError, "[Aa]mbiguous|[Cc]onflict"):
            extract_parameter_specs(conflict, "DRAW SAMPLE")
        with self.assertRaisesRegex(ValueError, "[Ee]xample|[Ff]unction"):
            extract_parameter_specs(EXAMPLE, "INVENTED COMMAND")

    def test_schema_source_is_rechecked_before_parameters_can_be_used(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            help_root = root / "vendor-help"
            help_root.mkdir()
            page = help_root / "sample.htm"
            page.write_text("<html><title>Parameter example</title><body><pre>" + EXAMPLE + "</pre></body></html>", encoding="utf8")
            library = HelpLibrary(root, help_root, version="Surpac 2020")
            library.build_index()
            source = {"document_id": "sample.htm", "source_sha256": hashlib.sha256(page.read_bytes()).hexdigest()}
            specs, receipt = load_parameter_specs(root, "DRAW SAMPLE", source, library=library)
            self.assertEqual(specs["parameters"]["sample_points"]["columns"], ["wx", "wy", "x", "y", "z"])
            self.assertEqual(receipt["source_sha256"], source["source_sha256"])
            self.assertEqual(receipt["relative_path"], "sample.htm")
            page.write_text(page.read_text(encoding="utf8").replace("wx wy", "wrong changed"), encoding="utf8")
            with self.assertRaisesRegex(ValueError, "[Dd]rift|[Cc]hanged"):
                load_parameter_specs(root, "DRAW SAMPLE", source, library=library)


if __name__ == "__main__":
    unittest.main()
