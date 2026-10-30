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


if __name__ == "__main__":
    unittest.main()
