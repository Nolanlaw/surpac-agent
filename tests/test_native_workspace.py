"""Copied database connection scope and byte preservation, without native mocks claiming execution."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from surpac_bridge.native_workspace import copy_inputs, fingerprint, relocate_ddb, verify_database_context
from surpac_bridge.native_parameters import render_body


class Manager:
    session_id = "sp-workspace-test"
    def __init__(self):
        self.records = {}
    def _command(self, command_id, intent, work):
        if command_id not in self.records:
            self.records[command_id] = dict(state="SUCCEEDED", **work(None))
        return self.records[command_id]


class NativeWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / ".tmp_test")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cwd = self.root / "runs/owned"
        self.cwd.mkdir(parents=True)
        self.manager = Manager()
        self.schema = 'DATABASE "课程"\r\n  TYPE "access2000"\r\n  DB_SPECIFIC "directory=E:/old/source"\r\n  TABLE collar\r\n    FIELD hole_id\r\n      TYPE character( 12)\r\n'

    def sources(self):
        ddb, mdb = self.root / "课程.ddb", self.root / "课程.mdb"
        ddb.write_bytes(self.schema.encode("gb18030"))
        mdb.write_bytes(b"fixture Access bytes; not a native execution proof")
        return [dict(source=str(f), source_sha256=fingerprint(f), name="course" + f.suffix) for f in (ddb, mdb)]

    def test_returned_native_path_can_be_used_as_a_literal_form_value(self):
        source = self.root / "source.str"
        source.write_bytes(b"explicit fixture bytes")
        result = copy_inputs(self.root, self.manager, self.cwd, "literal-path", [
            dict(source=str(source), source_sha256=fingerprint(source), name="copied.str")])
        native_path = result["files"][0]["native_path"]
        body = render_body({"frm00126": ["location"]},
                           {"frm00126": {"location": native_path}}, mode="apply")
        self.assertIn('location="' + native_path + '"', body)
        self.assertEqual(Path(native_path).read_bytes(), source.read_bytes())

    def test_database_copy_changes_only_connection_headers_and_preserves_sources(self):
        files = self.sources()
        result = copy_inputs(self.root, self.manager, self.cwd, "copy1", files, ddb_encoding="gb18030")
        copy = Path(result["database_copies"][0]["ddb"])
        text = copy.read_bytes().decode("gb18030")
        self.assertEqual(text.split("  TABLE")[1], self.schema.split("  TABLE")[1])
        self.assertIn('DATABASE "course"', text)
        self.assertIn('directory=' + copy.parent.as_posix(), text)
        for item in files:
            self.assertEqual(fingerprint(Path(item["source"])), item["source_sha256"])
        self.assertEqual(verify_database_context(self.root, self.manager.session_id, self.cwd)[0]["ddb"], str(copy))

    def test_external_odbc_and_ambiguous_headers_are_rejected(self):
        for text in (self.schema.replace('"access2000"', '"odbc"'),
                     self.schema + 'DATABASE "second"\n',
                     self.schema.replace('directory=E:/old/source', 'dsn=external')):
            with self.subTest(text=text), self.assertRaises(ValueError):
                relocate_ddb(text.encode("gb18030"), "course", self.cwd, "gb18030")

    def test_source_drift_refuses_before_destination_creation(self):
        files = self.sources()
        Path(files[1]["source"]).write_bytes(b"changed")
        with self.assertRaises(ValueError):
            copy_inputs(self.root, self.manager, self.cwd, "drift", files, ddb_encoding="gb18030")
        self.assertFalse((self.cwd / "inputs-drift").exists())

    def test_source_type_path_and_unpaired_definition_are_rejected(self):
        files = self.sources()
        for selected in ([files[0]], [dict(files[1], name="../escape.mdb")], [dict(files[1], name="code.tcl")]):
            with self.subTest(selected=selected), self.assertRaises(ValueError):
                copy_inputs(self.root, self.manager, self.cwd, "bad", selected, ddb_encoding="gb18030")

    def test_replayed_copy_is_checked_and_never_overwrites_a_modified_working_database(self):
        files = self.sources()
        result = copy_inputs(self.root, self.manager, self.cwd, "copy1", files, ddb_encoding="gb18030")
        database = Path(result["database_copies"][0]["mdb"])
        database.write_bytes(b"legitimate later edit")
        with self.assertRaises(ValueError):
            copy_inputs(self.root, self.manager, self.cwd, "copy1", files, ddb_encoding="gb18030")
        self.assertEqual(database.read_bytes(), b"legitimate later edit")

    def test_modified_connection_cannot_repoint_to_original(self):
        files = self.sources()
        result = copy_inputs(self.root, self.manager, self.cwd, "copy1", files, ddb_encoding="gb18030")
        copy = Path(result["database_copies"][0]["ddb"])
        copy.write_bytes(self.schema.encode("gb18030"))
        with self.assertRaises(ValueError):
            verify_database_context(self.root, self.manager.session_id, self.cwd)

    def test_saved_variogram_formats_can_be_staged_without_rewriting_bytes(self):
        import gzip
        originals = {"curve.evg": gzip.compress(b"synthetic file-copy fixture; not a native execution proof"),
                     "model.vgm": b"synthetic variogram model copy fixture\r\n"}
        selected = []
        for name, raw in originals.items():
            source = self.root / name
            source.write_bytes(raw)
            selected.append(dict(source=str(source), source_sha256=fingerprint(source), name=name))
        result = copy_inputs(self.root, self.manager, self.cwd, "saved-vg", selected)
        self.assertEqual(len(result["files"]), 2)
        for item in result["files"]:
            path = Path(item["native_path"])
            self.assertEqual(path.read_bytes(), originals[path.name])
            self.assertEqual(path.suffix, Path(item["source"]).suffix)
            self.assertEqual(fingerprint(Path(item["source"])), item["source_sha256"])

    def test_installed_cad_mesh_and_cloud_data_can_be_copied_byte_for_byte(self):
        originals = {
            "terrain.xyz": b"1000 2000 100\n1010 2000 101\n",
            "terrain.xyzrgb": b"1000 2000 100 255 0 0\n",
            "terrain.asc": b"1000 2000 100\n",
            "scan.las": b"LASF synthetic copy fixture; no import claim",
            "scan.laz": b"LASF compressed synthetic copy fixture; no import claim",
            "mesh.obj": b"v 1000 2000 100\nv 1010 2000 100\nv 1000 2010 100\nf 1 2 3\n",
            "drawing.dgn": b"synthetic DGN copy fixture; no native import claim",
        }
        selected = []
        for name, raw in originals.items():
            source = self.root / name
            source.write_bytes(raw)
            selected.append(dict(source=str(source), source_sha256=fingerprint(source), name=name))
        result = copy_inputs(self.root, self.manager, self.cwd, "cad-cloud", selected)
        for item in result["files"]:
            saved = Path(item["native_path"])
            self.assertEqual(saved.read_bytes(), originals[saved.name])
            self.assertEqual(fingerprint(Path(item["source"])), item["source_sha256"])
        self.assertFalse(result["native_execution_verified"])

    def test_new_data_types_do_not_admit_renamed_scripts_or_path_escapes(self):
        source = self.root / "script.tcl"
        source.write_bytes(b"exec unwanted")
        for name in ("scan.xyz", "mesh.obj", "../scan.xyz"):
            selected = [dict(source=str(source), source_sha256=fingerprint(source), name=name)]
            with self.subTest(name=name), self.assertRaises(ValueError):
                copy_inputs(self.root, self.manager, self.cwd, "bad-cloud", selected)
        self.assertFalse((self.cwd / "inputs-bad-cloud").exists())

    def test_native_dtm_keeps_paired_names_instead_of_breaking_internal_str_reference(self):
        dtm, string = self.root / "surface.dtm", self.root / "surface.str"
        dtm.write_bytes(b"surface.str,2040200000;algorithm=standard;fields=x,y\n")
        string.write_bytes(b"synthetic paired STR; not execution proof")
        files = [dict(source=str(p), source_sha256=fingerprint(p), name=p.name) for p in (dtm, string)]
        for selected in ([files[0]], [dict(files[0], name="upper.dtm"), dict(files[1], name="upper.str")]):
            with self.subTest(selected=selected), self.assertRaises(ValueError):
                copy_inputs(self.root, self.manager, self.cwd, "broken-pair", selected)
        self.assertFalse((self.cwd / "inputs-broken-pair").exists())
        result = copy_inputs(self.root, self.manager, self.cwd, "paired", files)
        self.assertEqual([Path(f["native_path"]).name for f in result["files"]], ["surface.dtm", "surface.str"])

    def test_explicit_compound_data_preserves_relative_dependencies_and_bytes(self):
        originals = {"terrain.sdm": b"synthetic SDM copy fixture; no native import claim",
            "mesh.obj": b"mtllib materials/mesh.mtl\n", "materials/mesh.mtl": b"map_Kd textures/rock.png\n",
            "materials/textures/rock.png": b"synthetic selected image bytes",
            "cloud.dspc": b"DSPC_Version 1.0\ncache\ncloud_DSCache\n",
            "cache/cloud_DSCache/index.dspc": b"synthetic cache index",
            "cache/cloud_DSCache/DEF_POSITION.dat": b"synthetic coordinates",
            "cache/cloud_DSCache/AV1.cgrpc": b"synthetic native cache chunk"}
        selected = []
        for name, raw in originals.items():
            source = self.root / "original" / name
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_bytes(raw)
            selected.append(dict(source=str(source), source_sha256=fingerprint(source), name=name))
        result = copy_inputs(self.root, self.manager, self.cwd, "compound", selected)
        for item in result["files"]:
            target = Path(item["native_path"])
            relative = target.relative_to(self.cwd / "inputs-compound").as_posix()
            self.assertEqual(target.read_bytes(), originals[relative])
            self.assertEqual(fingerprint(Path(item["source"])), item["source_sha256"])

    def test_compound_target_paths_cannot_escape_or_alias_windows_devices(self):
        source = self.root / "chunk.dat"
        source.write_bytes(b"selected data")
        for name in ("../chunk.dat", "cache/../../chunk.dat", "cache//chunk.dat",
                     "/cache/chunk.dat", "cache\\chunk.dat", "cache/CON.dat", "cache./chunk.dat"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                copy_inputs(self.root, self.manager, self.cwd, "bad-compound",
                    [dict(source=str(source), source_sha256=fingerprint(source), name=name)])
        self.assertFalse((self.cwd / "inputs-bad-compound").exists())

    def access_sources(self, header='DATABASE demo', extension='.accdb', extra=''):
        ddb = self.root / 'demo.ddb'
        database = self.root / ('demo' + extension)
        ddb.write_text(header + '\n  TYPE "access"\n' + extra +
                       '  DB_SPECIFIC "include_tables=collar"\n  TABLE collar\n' +
                       '    DB_SPECIFIC "include_fields=hole_id"\n    FIELD hole_id\n      TYPE character(12)\n', encoding='utf8')
        database.write_bytes(b'explicit local Access copy fixture, not native validity')
        return [dict(source=str(p), source_sha256=fingerprint(p), name='data/copied'+p.suffix)
                for p in (ddb, database)]

    def test_local_accdb_bare_and_quoted_names_without_directory_are_relocated(self):
        for index, header in enumerate(('DATABASE demo', 'DATABASE "demo"')):
            files = self.access_sources(header=header)
            before = Path(files[0]['source']).read_text(encoding='utf8')
            result = copy_inputs(self.root, self.manager, self.cwd, 'accdb'+str(index), files, ddb_encoding='utf-8')
            item = result['database_copies'][0]
            self.assertEqual(item['database_type'], 'access')
            self.assertEqual(Path(item['database_path']).suffix, '.accdb')
            copied = Path(item['ddb'])
            text = copied.read_text(encoding='utf8')
            self.assertEqual(text.split('  TABLE')[1], before.split('  TABLE')[1])
            self.assertIn('DATABASE "copied"', text)
            self.assertIn('directory='+copied.parent.as_posix(), text)
            self.assertEqual(verify_database_context(self.root, self.manager.session_id, self.cwd)[-1]['database_path'], item['database_path'])
            for original in files:
                self.assertEqual(fingerprint(Path(original['source'])), original['source_sha256'])

    def test_ambiguous_access_companions_and_external_connection_keys_refuse_before_copy(self):
        files = self.access_sources()
        other = self.root / 'demo.mdb'
        other.write_bytes(b'other local database')
        both = files + [dict(source=str(other), source_sha256=fingerprint(other), name='data/copied.mdb')]
        with self.assertRaises(ValueError):
            copy_inputs(self.root, self.manager, self.cwd, 'ambiguous', both, ddb_encoding='utf-8')
        self.assertFalse((self.cwd / 'inputs-ambiguous').exists())
        for key in ('dsn=external', 'server=remote', 'password=secret', 'connection=external', 'filename=E:/original.accdb'):
            selected = self.access_sources(extra='  DB_SPECIFIC "'+key+'"\n')
            with self.subTest(key=key), self.assertRaises(ValueError):
                copy_inputs(self.root, self.manager, self.cwd, 'bad-key', selected, ddb_encoding='utf-8')
            self.assertFalse((self.cwd / 'inputs-bad-key').exists())

    def test_context_rejects_database_name_type_and_companion_changes(self):
        files = self.access_sources()
        result = copy_inputs(self.root, self.manager, self.cwd, 'context-accdb', files, ddb_encoding='utf-8')
        item = result['database_copies'][0]
        ddb = Path(item['ddb'])
        original = ddb.read_text(encoding='utf8')
        for altered in (original.replace('DATABASE "copied"', 'DATABASE "other"'),
                        original.replace('TYPE "access"', 'TYPE "odbc"'),
                        original + '  DB_SPECIFIC "connection=external"\n'):
            ddb.write_text(altered, encoding='utf8')
            with self.subTest(altered=altered), self.assertRaises(ValueError):
                verify_database_context(self.root, self.manager.session_id, self.cwd)
        ddb.write_text(original, encoding='utf8')


if __name__ == "__main__":
    unittest.main()
