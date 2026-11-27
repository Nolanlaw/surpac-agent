"""Installed composite forms remain inert, source-bound parameter declarations."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from surpac_bridge.installed_forms import load_form, search_forms
from surpac_bridge.native_parameter_sources import load_parameter_specs
from surpac_bridge.native_parameters import render_body


class InstalledFormTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.forms = Path(self.temp.name)
        (self.forms / "Root.tcl").write_text('''proc unused {} {
          GuidoForm Fake { GuidoField forbidden {} }
        }
        GuidoForm frmComposite {
          -label "Composite editor"
          GuidoTabbedPane tabs { GuidoScript forms/Panel.tcl }
          GuidoField license_vendor_name { -default unchanged }
        }''', encoding="utf8")
        (self.forms / "Panel.tcl").write_text('''proc callback {} {
          GuidoField forbidden {}
        }
        GuidoPanel panel {
          GuidoFileBrowserField input_file { -null false }
          GuidoField amount { -format double\n -low_bound 0 }
          GuidoTable values {
            GuidoField x { -format double }
            GuidoField y { -format double }
          }
        }''', encoding="utf8")

    def test_includes_and_tables_are_discovered_without_callbacks(self):
        declaration, receipt = load_form(self.forms, "Forms/Root.tcl")
        self.assertEqual(declaration["form_id"], "frmComposite")
        self.assertEqual(set(declaration["fields"]), {"input_file", "amount"})
        self.assertEqual(list(declaration["tables"]["values"]["columns"]), ["x", "y"])
        self.assertEqual(len(receipt["dependencies"]), 2)
        self.assertEqual(receipt["excluded_administrative_fields"], ["license_vendor_name"])

    def test_included_bytes_are_part_of_citation_hash(self):
        _, receipt = load_form(self.forms, "Forms/Root.tcl")
        (self.forms / "Panel.tcl").write_text("GuidoPanel panel {}", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "changed"):
            load_form(self.forms, "Forms/Root.tcl", receipt["source_sha256"])

    def test_same_citation_compiles_data_for_an_eligible_command(self):
        _, receipt = load_form(self.forms, "Forms/Root.tcl")
        source = {key: receipt[key] for key in ("document_id", "source_sha256")}
        specs, evidence = load_parameter_specs(self.forms, "EXISTING NATIVE COMMAND", source,
                                               forms_dir=self.forms, catalogue_forms=("Root",))
        body = render_body({}, {"frmComposite": {
            "input_file": "copy.str", "amount": 2,
            "values": {"columns": ["x", "y"], "rows": [[1, 2], [3, 4]]}}},
                           parameter_specs=specs, mode="apply")
        self.assertIn('amount="2"', body)
        self.assertIn('values=table {x y}', body)
        self.assertEqual(evidence["association"], "OFFICIAL_CATALOGUE_FORM_CONTEXT")

    def test_unknown_and_administrative_fields_cannot_be_supplied(self):
        _, receipt = load_form(self.forms, "Forms/Root.tcl")
        source = {key: receipt[key] for key in ("document_id", "source_sha256")}
        specs, _ = load_parameter_specs(self.forms, "EXISTING NATIVE COMMAND", source,
                                       forms_dir=self.forms, catalogue_forms=("Root",))
        for field in ("license_vendor_name", "forbidden", "arbitrary"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                render_body({}, {"frmComposite": {field: "new"}}, parameter_specs=specs)

    def test_unrelated_installed_form_cannot_supply_the_commands_schema(self):
        _, receipt = load_form(self.forms, "Forms/Root.tcl")
        source = {key: receipt[key] for key in ("document_id", "source_sha256")}
        with self.assertRaisesRegex(ValueError, 'no documented association'):
            load_parameter_specs(self.forms, "EXISTING NATIVE COMMAND", source, forms_dir=self.forms)

    def test_cyclic_includes_are_rejected(self):
        (self.forms / "Panel.tcl").write_text("GuidoPanel panel { GuidoScript forms/Root.tcl }", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "cyclic"):
            load_form(self.forms, "Forms/Root.tcl")

    def test_missing_include_is_rejected(self):
        (self.forms / "Panel.tcl").unlink()
        with self.assertRaisesRegex(ValueError, "missing"):
            load_form(self.forms, "Forms/Root.tcl")

    def test_citation_cannot_select_arbitrary_paths(self):
        for value in ("Forms/../Root.tcl", "E:/Root.tcl", "Forms/Root.tcl/other", "Forms/[exec].tcl"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                load_form(self.forms, value)

    def test_dynamic_include_is_not_followed(self):
        (self.forms / "Root.tcl").write_text('''GuidoForm frmComposite {
            GuidoScript forms/$name.tcl
            GuidoField sibling { -format double }
        }''', encoding="utf8")
        declaration, receipt = load_form(self.forms, "Forms/Root.tcl")
        self.assertEqual(set(declaration["fields"]), {"sibling"})
        self.assertEqual(len(receipt["dependencies"]), 1)

    def test_form_search_has_stable_pagination_and_hashes(self):
        result = search_forms(self.forms, "Root", 1, 0)
        self.assertEqual(result["total_matches"], 1)
        self.assertEqual(result["matches"][0]["form_id"], "frmComposite")
        empty = search_forms(self.forms, "Root", 1, 1, result["catalog_sha256"])
        self.assertEqual(empty["returned_count"], 0)
        (self.forms / "Root.tcl").write_text("GuidoForm frmOther {}", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "changed"):
            search_forms(self.forms, "Root", 1, 1, result["catalog_sha256"])


if __name__ == "__main__":
    unittest.main()
