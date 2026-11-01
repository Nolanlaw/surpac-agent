"""Tests for native Stope Optimization activity XML project validation."""
import hashlib
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from surpac_bridge.stope_project import validate_stope_project

FIXTURE_XML = ROOT / "examples/stope_optimizer/project.template.xml"

MINIMAL_VALID_XML = """<?xml version="1.0"?>
<Activity description="TEST" version="3.1.1">
  <Input>
    <block_model>
      <input_data>
        <geovia_blockmodel file_name="model.mdl" />
      </input_data>
      <field name="density" default="2.7" />
    </block_model>
  </Input>
  <Output>
    <stope_wireframe>
      <output_data_wireframe>
        <geovia_output_triangulation database_name="out.dtm" />
      </output_data_wireframe>
    </stope_wireframe>
    <stope_report>
      <detailed_report>
        <output_data>
          <csv file_name="out.csv" />
        </output_data>
      </detailed_report>
    </stope_report>
  </Output>
  <Logger>
    <log_file name="run.log" />
  </Logger>
</Activity>
"""


class StopeProjectValidationTests(unittest.TestCase):
    def setUp(self):
        tmp_base = ROOT / ".tmp_test"
        tmp_base.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=tmp_base)
        self.addCleanup(self.temp.cleanup)
        self.owned_cwd = Path(self.temp.name).resolve()

    def _write_xml(self, content: str, filename: str = "activity.xml") -> Path:
        path = self.owned_cwd / filename
        path.write_text(content, encoding="utf-8")
        return path

    def test_valid_native_fixture(self):
        """Validate the authentic vendor-generated synthetic native-activity.xml."""
        self.assertTrue(FIXTURE_XML.is_file(), f"Fixture missing: {FIXTURE_XML}")
        stat_before = FIXTURE_XML.stat()
        bytes_before = FIXTURE_XML.read_bytes()

        res = validate_stope_project(
            FIXTURE_XML,
            ROOT,
            None,
            require_inputs=False,
            require_fresh_outputs=False,
        )

        self.assertEqual(res["manifest_sha256"], hashlib.sha256(bytes_before).hexdigest())
        self.assertEqual(res["manifest_xml_sha"], res["manifest_sha256"])
        self.assertIn("sso_synthetic.mdl", res["paths"])
        self.assertIn("sso_out/run_v6.dtm", res["paths"])
        self.assertIn("sso_out/run_v6.csv", res["paths"])
        self.assertIn("sso_out/run_v6.log", res["paths"])

        self.assertEqual(res["roles"]["sso_synthetic.mdl"], "input")
        self.assertEqual(res["roles"]["sso_out/run_v6.dtm"], "output")
        self.assertEqual(res["roles"]["sso_out/run_v6.csv"], "output")
        self.assertEqual(res["roles"]["sso_out/run_v6.log"], "output")

        # Confirm source file was not modified on disk
        stat_after = FIXTURE_XML.stat()
        self.assertEqual(bytes_before, FIXTURE_XML.read_bytes())
        self.assertEqual(stat_before.st_mtime_ns, stat_after.st_mtime_ns)

    def test_valid_project_with_existing_inputs_and_fresh_outputs(self):
        """When require_inputs and require_fresh_outputs are True, bind SHA and verify output freshness."""
        xml_path = self._write_xml(MINIMAL_VALID_XML)
        model_file = self.owned_cwd / "model.mdl"
        model_content = b"DUMMY_BLOCKMODEL_BYTES"
        model_file.write_bytes(model_content)
        expected_model_sha = hashlib.sha256(model_content).hexdigest()

        res = validate_stope_project(
            xml_path,
            self.owned_cwd,
            expected_dtd=None,
            require_inputs=True,
            require_fresh_outputs=True,
        )

        self.assertEqual(res["sha256"]["model.mdl"], expected_model_sha)
        self.assertIsNone(res["sha256"]["out.dtm"])
        self.assertIsNone(res["sha256"]["out.csv"])
        self.assertIsNone(res["sha256"]["run.log"])

    def test_valid_project_with_local_system_dtd(self):
        """Test DOCTYPE SYSTEM matching expected_dtd correctly strips in memory."""
        dtd_file = self.owned_cwd / "test_activity.dtd"
        dtd_file.write_text("<!-- mock dtd -->", encoding="utf-8")

        # Insert DOCTYPE after <?xml version="1.0"?>
        parts = MINIMAL_VALID_XML.split("?>", 1)
        xml_text = f'{parts[0]}?>\n<!DOCTYPE Activity SYSTEM "{dtd_file.as_posix()}">{parts[1]}'
        xml_path = self._write_xml(xml_text)

        res = validate_stope_project(
            xml_path,
            self.owned_cwd,
            expected_dtd=dtd_file,
            require_inputs=False,
            require_fresh_outputs=False,
        )
        self.assertEqual(res["roles"]["model.mdl"], "input")

    def test_reject_entity_declaration(self):
        """ENTITY declarations must be rejected."""
        evil_xml = """<?xml version="1.0"?>
<!DOCTYPE Activity SYSTEM "test.dtd" [
  <!ENTITY xxe SYSTEM "file:///etc/passwd">
]>
<Activity><Input><geovia_blockmodel file_name="model.mdl"/></Input></Activity>"""
        xml_path = self._write_xml(evil_xml)
        with self.assertRaises(ValueError) as ctx:
            validate_stope_project(xml_path, self.owned_cwd, expected_dtd=None)
        self.assertIn("ENTITY", str(ctx.exception).upper())

    def test_reject_internal_dtd_subset(self):
        """Internal DTD subsets within DOCTYPE must be rejected."""
        subset_xml = """<?xml version="1.0"?>
<!DOCTYPE Activity SYSTEM "test.dtd" [
  <!-- internal comment -->
]>
<Activity><Input><geovia_blockmodel file_name="model.mdl"/></Input></Activity>"""
        xml_path = self._write_xml(subset_xml)
        with self.assertRaises(ValueError) as ctx:
            validate_stope_project(xml_path, self.owned_cwd, expected_dtd=None)
        self.assertIn("internal", str(ctx.exception).lower())

    def test_reject_public_dtd(self):
        """PUBLIC DTD declarations must be rejected."""
        public_xml = """<?xml version="1.0"?>
<!DOCTYPE Activity PUBLIC "-//GEOVIA//DTD Stope//EN" "test.dtd">
<Activity><Input><geovia_blockmodel file_name="model.mdl"/></Input></Activity>"""
        xml_path = self._write_xml(public_xml)
        with self.assertRaises(ValueError) as ctx:
            validate_stope_project(xml_path, self.owned_cwd, expected_dtd=None)
        self.assertIn("PUBLIC", str(ctx.exception).upper())

    def test_reject_remote_url_dtd(self):
        """Remote URL DTDs must be rejected."""
        remote_xml = """<?xml version="1.0"?>
<!DOCTYPE Activity SYSTEM "http://example.com/activity.dtd">
<Activity><Input><geovia_blockmodel file_name="model.mdl"/></Input></Activity>"""
        xml_path = self._write_xml(remote_xml)
        with self.assertRaises(ValueError) as ctx:
            validate_stope_project(xml_path, self.owned_cwd, expected_dtd="dummy.dtd")
        self.assertIn("URL", str(ctx.exception).upper())

    def test_reject_mismatched_system_dtd(self):
        """Mismatched SYSTEM DTD must be rejected."""
        dtd1 = self.owned_cwd / "expected.dtd"
        dtd1.write_text("<!-- dtd 1 -->", encoding="utf-8")
        dtd2 = self.owned_cwd / "other.dtd"
        dtd2.write_text("<!-- dtd 2 -->", encoding="utf-8")

        xml_text = f"""<?xml version="1.0"?>
<!DOCTYPE Activity SYSTEM "{dtd2.as_posix()}">
<Activity><Input><geovia_blockmodel file_name="model.mdl"/></Input></Activity>"""
        xml_path = self._write_xml(xml_text)

        with self.assertRaises(ValueError) as ctx:
            validate_stope_project(xml_path, self.owned_cwd, expected_dtd=dtd1)
        self.assertIn("does not match expected DTD", str(ctx.exception))

    def test_reject_doctype_when_expected_dtd_none(self):
        """If DOCTYPE is present but expected_dtd=None, reject."""
        dtd_file = self.owned_cwd / "some.dtd"
        dtd_file.write_text("<!-- dtd -->", encoding="utf-8")
        xml_text = f"""<?xml version="1.0"?>
<!DOCTYPE Activity SYSTEM "{dtd_file.as_posix()}">
<Activity><Input><geovia_blockmodel file_name="model.mdl"/></Input></Activity>"""
        xml_path = self._write_xml(xml_text)
        with self.assertRaises(ValueError) as ctx:
            validate_stope_project(xml_path, self.owned_cwd, expected_dtd=None)
        self.assertIn("expected_dtd was not provided", str(ctx.exception))

    def test_reject_wrong_root_element(self):
        """Root element other than Activity must be rejected."""
        wrong_root_xml = """<?xml version="1.0"?>
<Scenario><Input><geovia_blockmodel file_name="model.mdl"/></Input></Scenario>"""
        xml_path = self._write_xml(wrong_root_xml)
        with self.assertRaises(ValueError) as ctx:
            validate_stope_project(xml_path, self.owned_cwd, expected_dtd=None)
        self.assertIn("Activity", str(ctx.exception))

    def test_reject_size_exceeding_2mib(self):
        """Project XML exceeding 2 MiB bound must be rejected."""
        xml_path = self.owned_cwd / "large.xml"
        # Write a file slightly over 2 MiB
        with xml_path.open("wb") as stream:
            stream.write(b"<Activity><!-- " + b"A" * (2 * 1024 * 1024) + b" --></Activity>")
        with self.assertRaises(ValueError) as ctx:
            validate_stope_project(xml_path, self.owned_cwd, expected_dtd=None)
        self.assertIn("exceeds 2 MiB bound", str(ctx.exception))

    def test_reject_path_traversal_and_absolute(self):
        """Test path syntax violations: traversal, absolute, UNC, URL, drive, globs, env vars."""
        bad_paths = [
            "../model.mdl",
            "sub/../../model.mdl",
            "/var/model.mdl",
            "\\Windows\\model.mdl",
            "C:/data/model.mdl",
            "\\\\server\\share\\model.mdl",
            "http://example.com/model.mdl",
            "model*.mdl",
            "model?.mdl",
            "%APPDATA%/model.mdl",
            "$HOME/model.mdl",
            "sub//model.mdl",
            "model.mdl ",
            "model.mdl.",
            "CON.mdl",
            "NUL",
            "model\x00.mdl",
            "模型.mdl",
        ]
        for bp in bad_paths:
            xml_text = f"""<?xml version="1.0"?>
<Activity>
  <Input><geovia_blockmodel file_name="{bp}"/></Input>
</Activity>"""
            xml_path = self._write_xml(xml_text, "bad_path.xml")
            with self.assertRaises(ValueError, msg=f"Failed to reject bad path: {bp}"):
                validate_stope_project(xml_path, self.owned_cwd, expected_dtd=None)

    def test_symlink_escape_if_permitted(self):
        """Verify symlinked parent directories resolving outside owned_cwd are rejected."""
        outside_dir = self.owned_cwd.parent / "outside_dir"
        outside_dir.mkdir(exist_ok=True)
        self.addCleanup(lambda: shutil.rmtree(outside_dir, ignore_errors=True))

        link_dir = self.owned_cwd / "link_dir"
        try:
            link_dir.symlink_to(outside_dir, target_is_directory=True)
        except OSError:
            self.skipTest("Symlink creation requires elevated privilege on this Windows host")

        xml_text = """<?xml version="1.0"?>
<Activity>
  <Input><geovia_blockmodel file_name="link_dir/model.mdl"/></Input>
</Activity>"""
        xml_path = self._write_xml(xml_text)
        with self.assertRaises(ValueError) as ctx:
            validate_stope_project(xml_path, self.owned_cwd, expected_dtd=None)
        self.assertIn("resolves outside owned working directory", str(ctx.exception))

    def test_missing_geovia_blockmodel_input(self):
        """Must have at least one geovia_blockmodel input referencing a .mdl file."""
        # No geovia_blockmodel at all
        xml_no_bm = """<?xml version="1.0"?>
<Activity><Input><data file_name="data.csv"/></Input></Activity>"""
        with self.assertRaises(ValueError) as ctx:
            validate_stope_project(self._write_xml(xml_no_bm), self.owned_cwd, expected_dtd=None)
        self.assertIn("geovia_blockmodel", str(ctx.exception))

        # geovia_blockmodel under Output instead of Input
        xml_bm_output = """<?xml version="1.0"?>
<Activity><Output><geovia_blockmodel file_name="model.mdl"/></Output></Activity>"""
        with self.assertRaises(ValueError) as ctx:
            validate_stope_project(self._write_xml(xml_bm_output), self.owned_cwd, expected_dtd=None)
        self.assertIn("geovia_blockmodel", str(ctx.exception))

        # geovia_blockmodel referencing non-.mdl
        xml_bm_non_mdl = """<?xml version="1.0"?>
<Activity><Input><geovia_blockmodel file_name="model.csv"/></Input></Activity>"""
        with self.assertRaises(ValueError) as ctx:
            validate_stope_project(self._write_xml(xml_bm_non_mdl), self.owned_cwd, expected_dtd=None)
        self.assertIn(".mdl", str(ctx.exception))

    def test_missing_input_file_when_required(self):
        """When require_inputs=True, missing referenced input files must raise FileNotFoundError."""
        xml_path = self._write_xml(MINIMAL_VALID_XML)
        with self.assertRaises(FileNotFoundError) as ctx:
            validate_stope_project(
                xml_path,
                self.owned_cwd,
                expected_dtd=None,
                require_inputs=True,
                require_fresh_outputs=False,
            )
        self.assertIn("model.mdl", str(ctx.exception))

    def test_existing_output_collision(self):
        """When require_fresh_outputs=True, pre-existing output files must raise FileExistsError."""
        xml_path = self._write_xml(MINIMAL_VALID_XML)
        # Create input
        (self.owned_cwd / "model.mdl").write_bytes(b"DATA")
        # Create stale output
        (self.owned_cwd / "out.csv").write_text("existing data", encoding="utf-8")

        with self.assertRaises(FileExistsError) as ctx:
            validate_stope_project(
                xml_path,
                self.owned_cwd,
                expected_dtd=None,
                require_inputs=True,
                require_fresh_outputs=True,
            )
        self.assertIn("out.csv", str(ctx.exception))

    def test_dtm_paired_str_collision(self):
        """When require_fresh_outputs=True, existing paired .str for output .dtm must raise FileExistsError."""
        xml_path = self._write_xml(MINIMAL_VALID_XML)
        (self.owned_cwd / "model.mdl").write_bytes(b"DATA")
        # Create paired STR for out.dtm
        (self.owned_cwd / "out.str").write_text("existing paired str", encoding="utf-8")

        with self.assertRaises(FileExistsError) as ctx:
            validate_stope_project(
                xml_path,
                self.owned_cwd,
                expected_dtd=None,
                require_inputs=True,
                require_fresh_outputs=True,
            )
        self.assertIn("Paired STR", str(ctx.exception))

    def test_same_input_and_output_collision(self):
        """Same path declared as both input and output must be refused."""
        collision_xml = """<?xml version="1.0"?>
<Activity>
  <Input><geovia_blockmodel file_name="model.mdl"/></Input>
  <Output><file file_name="model.mdl"/></Output>
</Activity>"""
        xml_path = self._write_xml(collision_xml)
        with self.assertRaises(ValueError) as ctx:
            validate_stope_project(
                xml_path,
                self.owned_cwd,
                expected_dtd=None,
                require_inputs=False,
                require_fresh_outputs=False,
            )
        self.assertIn("both input and output", str(ctx.exception))

    def test_paired_str_as_input_collision(self):
        """Paired STR of an output DTM declared as input must be refused."""
        collision_xml = """<?xml version="1.0"?>
<Activity>
  <Input>
    <geovia_blockmodel file_name="model.mdl"/>
    <data file_name="out.str"/>
  </Input>
  <Output><geovia_output_triangulation database_name="out.dtm"/></Output>
</Activity>"""
        xml_path = self._write_xml(collision_xml)
        with self.assertRaises(ValueError) as ctx:
            validate_stope_project(
                xml_path,
                self.owned_cwd,
                expected_dtd=None,
                require_inputs=False,
                require_fresh_outputs=False,
            )
        self.assertIn("paired STR", str(ctx.exception))

    def test_duplicate_output_collision(self):
        """Declaring the same output path multiple times must be refused."""
        dup_output_xml = """<?xml version="1.0"?>
<Activity>
  <Input><geovia_blockmodel file_name="model.mdl"/></Input>
  <Output>
    <csv file_name="out.csv"/>
    <stope_report><detailed_report><csv file_name="out.csv"/></detailed_report></stope_report>
  </Output>
</Activity>"""
        xml_path = self._write_xml(dup_output_xml)
        with self.assertRaises(ValueError) as ctx:
            validate_stope_project(
                xml_path,
                self.owned_cwd,
                expected_dtd=None,
                require_inputs=False,
                require_fresh_outputs=False,
            )
        self.assertIn("Duplicate output path", str(ctx.exception))

    def test_unknown_path_context_rejected(self):
        """Elements with path attributes in unknown contexts must be rejected."""
        unknown_context_xml = """<?xml version="1.0"?>
<Activity>
  <Input><geovia_blockmodel file_name="model.mdl"/></Input>
  <ArbitraryContext>
    <data file_name="data.txt"/>
  </ArbitraryContext>
</Activity>"""
        xml_path = self._write_xml(unknown_context_xml)
        with self.assertRaises(ValueError) as ctx:
            validate_stope_project(
                xml_path,
                self.owned_cwd,
                expected_dtd=None,
                require_inputs=False,
                require_fresh_outputs=False,
            )
        self.assertIn("Unknown file-bearing context", str(ctx.exception))

    def test_non_path_field_names_unchanged(self):
        """Non-path attributes named 'name' (e.g. vendor name, field name) are not treated as paths."""
        xml_with_fields = """<?xml version="1.0"?>
<Activity>
  <License><vendor name="geovia" product_suite="ug"/></License>
  <Input>
    <block_model>
      <input_data><geovia_blockmodel file_name="model.mdl"/></input_data>
      <field name="gold_grade" default="0.0"/>
      <field name="waste_density" default="2.7"/>
    </block_model>
  </Input>
  <Control>
    <scenario name="baseline_scenario"/>
  </Control>
</Activity>"""
        xml_path = self._write_xml(xml_with_fields)
        (self.owned_cwd / "model.mdl").write_bytes(b"DATA")
        res = validate_stope_project(
            xml_path,
            self.owned_cwd,
            expected_dtd=None,
            require_inputs=True,
            require_fresh_outputs=False,
        )
        self.assertEqual(res["paths"], ["model.mdl"])


if __name__ == "__main__":
    unittest.main()
