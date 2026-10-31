"""Guard the STR layout observed with the real Surpac 2020 reader.

The native roundtrip evidence is public070-spaced-state: inserting a space in
empty D1 restores the exact geometry digest. Python CSV self-roundtrips alone
cannot detect the native parser's delimiter consumption.
"""
import csv
import io
from pathlib import Path
import tempfile
import unittest

from surpac_bridge.session_commands import normalize_geometry, read_native_string, write_native_string


class EmptyFirstDescriptionTests(unittest.TestCase):
    def test_empty_d1_uses_native_placeholder_without_shifting_higher_fields(self):
        row = dict(string_id=2, segment_index=0, point_index=0,
                   x=80, y=0, z=100, d1="", d2="80.000000", d3="TS", d100="last")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "road.str"
            write_native_string(path, [row])
            fields = list(csv.reader(io.StringIO(path.read_text(encoding="gb18030"))))[2]
            self.assertEqual(fields[4], " ")
            self.assertEqual(fields[5:7], ["80.000000", "TS"])
            self.assertEqual(fields[103], "last")
            self.assertEqual(read_native_string(path), normalize_geometry([row]))

    def test_nonempty_d1_and_later_empty_fields_are_unchanged(self):
        row = dict(string_id=1, segment_index=0, point_index=0,
                   x=1, y=2, z=3, d1="PI", d2="", d3="", d4="20")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "ip.str"
            write_native_string(path, [row])
            fields = list(csv.reader(io.StringIO(path.read_text(encoding="gb18030"))))[2]
            self.assertEqual(fields[4:8], ["PI", "", "", "20"])
            self.assertEqual(read_native_string(path), normalize_geometry([row]))


if __name__ == "__main__":
    unittest.main()
