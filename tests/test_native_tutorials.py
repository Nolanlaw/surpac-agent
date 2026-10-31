"""Installed examples are searchable source evidence, never executed scripts."""
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tools")]
from surpac_bridge.help_library import HelpLibrary
from surpac_bridge.native_tutorials import literal_examples
from surpac_bridge.native_parameter_sources import load_command_source, load_parameter_specs
from surpac_bridge.native_parameters import render_body


SOURCE = '''# SclFunction "IGNORED COMMENT" { unsafe="no" }
set text {SclFunction "IGNORED DATA" { unsafe="no" }}
proc hidden {} { SclFunction "IGNORED PROCEDURE" { unsafe="no" } }
set status [ SclFunction "BEARING AND DISTANCE" {
select_point=table { objectx objecty objectz } {
{ "0" "0" "0" }
{ "3" "4" "5" }
}
}]
'''


class TutorialTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.tutorials = self.root / "installed/tutorials"
        self.tutorials.mkdir(parents=True)
        self.path = self.tutorials / "example.tcl"
        self.path.write_text(SOURCE, encoding="utf8")
        self.library = HelpLibrary(self.root / "project", self.root / "installed/help",
                                   "Surpac 2020", tutorial_root=self.tutorials)

    def source(self):
        hit = self.library.search("tutorial:BEARING AND DISTANCE", 3)["results"][0]
        return dict(document_id=hit["document_id"], source_sha256=hit["source_sha256"])

    def test_only_literal_actual_call_is_an_example(self):
        examples = list(literal_examples(SOURCE))
        self.assertEqual([e["function_name"] for e in examples], ["BEARING AND DISTANCE"])
        self.assertEqual(examples[0]["line"], 4)

    def test_search_and_read_need_no_html_index_and_preserve_original_hash(self):
        source = self.source()
        result = self.library.read(source["document_id"], 4, 6, source["source_sha256"])
        self.assertEqual(result["source_kind"], "INSTALLED_TUTORIAL_TCL")
        self.assertEqual(result["source_sha256"], hashlib.sha256(self.path.read_bytes()).hexdigest())
        self.assertIn('SclFunction "BEARING AND DISTANCE"', result["content"])
        self.assertFalse(self.library.db_path.exists())

    def test_canonical_command_finds_its_literal_example_without_prefix_or_html(self):
        found = self.library.search("BEARING AND DISTANCE", 3)
        self.assertEqual(found["lookup_strategy"], "EXACT_INSTALLED_SCL_EXAMPLE")
        self.assertEqual(found["results"][0]["function_name"], "BEARING AND DISTANCE")
        self.assertEqual(found["results"][0]["source_sha256"], hashlib.sha256(self.path.read_bytes()).hexdigest())
        self.assertFalse(self.library.db_path.exists())
        source = {key: found["results"][0][key] for key in ("document_id", "source_sha256")}
        specs, _ = load_parameter_specs(self.root, "BEARING AND DISTANCE", source, library=self.library)
        self.assertEqual(specs["parameters"]["select_point"]["columns"], ["objectx", "objecty", "objectz"])

    def test_commented_command_cannot_take_the_canonical_example_route(self):
        with self.assertRaises((ValueError, FileNotFoundError)):
            self.library.search("IGNORED COMMENT", 3)

    def test_exact_example_admits_command_and_literal_table(self):
        source = self.source()
        proof = load_command_source(self.root, "BEARING AND DISTANCE", source, library=self.library)
        self.assertEqual(proof["evidence_kind"], "LITERAL_SCLFUNCTION")
        specs, evidence = load_parameter_specs(self.root, "BEARING AND DISTANCE", source, library=self.library)
        self.assertEqual(specs["parameters"]["select_point"]["columns"], ["objectx", "objecty", "objectz"])
        body = render_body({}, parameters={"select_point": dict(columns=["objectx", "objecty", "objectz"],
            rows=[[1., 2., 3.], [4., 5., 6.]])}, parameter_specs=specs, mode="apply")
        self.assertIn('select_point=table {objectx objecty objectz}', body)
        self.assertEqual(evidence["source"], "INSTALLED_TUTORIAL_TCL")

    def test_comments_data_and_other_function_cannot_grant_command(self):
        for name in ("IGNORED COMMENT", "IGNORED DATA", "IGNORED PROCEDURE", "POINT EDIT"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                load_command_source(self.root, name, self.source(), library=self.library)

    def test_source_drift_and_path_escape_are_refused(self):
        source = self.source()
        self.path.write_text(SOURCE + "# changed\n", encoding="utf8")
        with self.assertRaises(ValueError):
            self.library.read(source["document_id"], expected_sha256=source["source_sha256"])
        for bad in ("Tutorials/../secret.tcl", "Tutorials/C:/secret.tcl", "Tutorials//secret.tcl", "Tutorials/other.py"):
            with self.subTest(path=bad), self.assertRaises(ValueError):
                self.library.read(bad)

    def test_bad_vendor_example_does_not_disable_other_installed_examples(self):
        (self.tutorials / "broken.tcl").write_text('SclFunction "BROKEN" { value="unterminated"', encoding="utf8")
        result = self.library.search("tutorial:BEARING AND DISTANCE", 3)
        self.assertEqual(result["total_matches"], 1)
        self.assertEqual(result["incomplete_sources"], 1)
        self.assertEqual(result["source_issues"][0]["document_id"], "Tutorials/broken.tcl")


if __name__ == "__main__":
    unittest.main()
