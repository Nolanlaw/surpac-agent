"""Tests for DXF unit inspection and declaration invariants."""
import hashlib
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from surpac_bridge.dxf_units import (
    CANONICAL_UNITS,
    MAX_DXF_SIZE,
    declare_dxf_units,
    inspect_dxf_units,
)


class TestDxfUnits(unittest.TestCase):
    def test_absent_insunits_inserted_before_endsec(self):
        raw = (
            b"  0\r\nSECTION\r\n"
            b"  2\r\nHEADER\r\n"
            b"  9\r\n$ACADVER\r\n"
            b"  1\r\nAC1018\r\n"
            b"  0\r\nENDSEC\r\n"
            b"  0\r\nEOF\r\n"
        )
        insp = inspect_dxf_units(raw)
        self.assertFalse(insp["has_insunits"])
        self.assertIsNone(insp["insunits_code"])
        self.assertIsNone(insp["insunits_unit"])

        out, proof = declare_dxf_units(raw, "metre")
        self.assertTrue(proof["insunits_inserted"])
        self.assertTrue(proof["insunits_changed"])
        self.assertIsNone(proof["unit_code_before"])
        self.assertEqual(proof["unit_code_after"], 6)
        self.assertEqual(proof["unit_declaration"], "metre")
        self.assertTrue(proof["all_other_bytes_retained"])
        self.assertTrue(proof["prefix_retained"])
        self.assertTrue(proof["suffix_retained"])

        out_insp = inspect_dxf_units(out)
        self.assertTrue(out_insp["has_insunits"])
        self.assertEqual(out_insp["insunits_code"], 6)
        self.assertEqual(out_insp["insunits_unit"], "metre")
        self.assertIn(b"$INSUNITS\r\n 70\r\n     6\r\n  0\r\nENDSEC\r\n", out)

    def test_changed_insunits_and_padding_preservation(self):
        raw = (
            b"  0\r\nSECTION\r\n"
            b"  2\r\nHEADER\r\n"
            b"  9\r\n$ACADVER\r\n"
            b"  1\r\nAC1018\r\n"
            b"  9\r\n$INSUNITS\r\n"
            b" 70\r\n     1\r\n"
            b"  0\r\nENDSEC\r\n"
            b"  0\r\nEOF\r\n"
        )
        out, proof = declare_dxf_units(raw, "metre")
        self.assertTrue(proof["insunits_changed"])
        self.assertFalse(proof["insunits_inserted"])
        self.assertEqual(proof["unit_code_before"], 1)
        self.assertEqual(proof["unit_code_after"], 6)
        self.assertEqual(proof["unit_declaration"], "metre")
        self.assertTrue(proof["all_other_bytes_retained"])
        self.assertIn(b" 70\r\n     6\r\n", out)
        self.assertNotIn(b" 70\r\n     1\r\n", out)

    def test_already_correct_insunits_noop(self):
        raw = (
            b"  0\r\nSECTION\r\n"
            b"  2\r\nHEADER\r\n"
            b"  9\r\n$ACADVER\r\n"
            b"  1\r\nAC1018\r\n"
            b"  9\r\n$INSUNITS\r\n"
            b" 70\r\n     6\r\n"
            b"  0\r\nENDSEC\r\n"
            b"  0\r\nEOF\r\n"
        )
        out, proof = declare_dxf_units(raw, "metre")
        self.assertEqual(out, raw)
        self.assertEqual(proof["original_sha256"], proof["output_sha256"])
        self.assertFalse(proof["insunits_changed"])
        self.assertFalse(proof["insunits_inserted"])
        self.assertEqual(proof["unit_code_before"], 6)
        self.assertEqual(proof["unit_code_after"], 6)
        self.assertTrue(proof["all_other_bytes_retained"])

    def test_all_canonical_units_and_aliases(self):
        template = (
            b"0\nSECTION\n"
            b"2\nHEADER\n"
            b"9\n$ACADVER\n"
            b"1\nAC1015\n"
            b"9\n$INSUNITS\n"
            b"70\n0\n"
            b"0\nENDSEC\n"
            b"0\nEOF\n"
        )
        expectations = [
            ("unitless", 0, "unitless"),
            ("none", 0, "unitless"),
            (0, 0, "unitless"),
            ("inch", 1, "inch"),
            ("inches", 1, "inch"),
            ("in", 1, "inch"),
            (1, 1, "inch"),
            ("foot", 2, "foot"),
            ("feet", 2, "foot"),
            ("ft", 2, "foot"),
            (2, 2, "foot"),
            ("millimetre", 4, "millimetre"),
            ("millimeter", 4, "millimetre"),
            ("mm", 4, "millimetre"),
            (4, 4, "millimetre"),
            ("centimetre", 5, "centimetre"),
            ("centimeter", 5, "centimetre"),
            ("cm", 5, "centimetre"),
            (5, 5, "centimetre"),
            ("metre", 6, "metre"),
            ("meter", 6, "metre"),
            ("m", 6, "metre"),
            (6, 6, "metre"),
            ("kilometre", 7, "kilometre"),
            ("kilometer", 7, "kilometre"),
            ("km", 7, "kilometre"),
            (7, 7, "kilometre"),
        ]
        for unit_input, expected_code, expected_name in expectations:
            with self.subTest(unit_input=unit_input):
                out, proof = declare_dxf_units(template, unit_input)
                self.assertEqual(proof["unit_code_after"], expected_code)
                self.assertEqual(proof["unit_declaration"], expected_name)
                insp = inspect_dxf_units(out)
                self.assertEqual(insp["insunits_code"], expected_code)
                self.assertEqual(insp["insunits_unit"], expected_name)

    def test_misleading_same_text_in_entity_sections_unchanged(self):
        raw = (
            b"  0\r\nSECTION\r\n"
            b"  2\r\nHEADER\r\n"
            b"  9\r\n$ACADVER\r\n"
            b"  1\r\nAC1018\r\n"
            b"  9\r\n$INSUNITS\r\n"
            b" 70\r\n     1\r\n"
            b"  0\r\nENDSEC\r\n"
            b"  0\r\nSECTION\r\n"
            b"  2\r\nENTITIES\r\n"
            b"  0\r\nTEXT\r\n"
            b"  1\r\n$INSUNITS\r\n"
            b" 70\r\n1\r\n"
            b"  0\r\nENDSEC\r\n"
            b"  0\r\nEOF\r\n"
        )
        out, proof = declare_dxf_units(raw, "metre")
        self.assertIn(b"  1\r\n$INSUNITS\r\n 70\r\n1\r\n", out)
        self.assertTrue(proof["all_other_bytes_retained"])

    def test_raw_nonascii_byte_payload_retained(self):
        raw = (
            b"  0\r\nSECTION\r\n"
            b"  2\r\nHEADER\r\n"
            b"  9\r\n$ACADVER\r\n"
            b"  1\r\nAC1018\r\n"
            b"  9\r\n$INSUNITS\r\n"
            b" 70\r\n     1\r\n"
            b"  0\r\nENDSEC\r\n"
            b"  0\r\nSECTION\r\n"
            b"  2\r\nENTITIES\r\n"
            b"  0\r\nTEXT\r\n"
            b"  8\r\n\xb1\xea\xb8\xdf\xb2\xe3\r\n"
            b"  1\r\n\xb2\xe2\xc1\xbf\xca\xfd\xbe\xdd\r\n"
            b"  0\r\nENDSEC\r\n"
            b"  0\r\nEOF\r\n"
        )
        out, proof = declare_dxf_units(raw, "metre")
        self.assertIn(b"\xb1\xea\xb8\xdf\xb2\xe3", out)
        self.assertIn(b"\xb2\xe2\xc1\xbf\xca\xfd\xbe\xdd", out)
        self.assertTrue(proof["all_other_bytes_retained"])

    def test_keep_measurement_and_lunits_unchanged(self):
        raw = (
            b"  0\r\nSECTION\r\n"
            b"  2\r\nHEADER\r\n"
            b"  9\r\n$ACADVER\r\n"
            b"  1\r\nAC1018\r\n"
            b"  9\r\n$MEASUREMENT\r\n"
            b" 70\r\n     0\r\n"
            b"  9\r\n$LUNITS\r\n"
            b" 70\r\n     2\r\n"
            b"  9\r\n$INSUNITS\r\n"
            b" 70\r\n     1\r\n"
            b"  0\r\nENDSEC\r\n"
            b"  0\r\nEOF\r\n"
        )
        insp_before = inspect_dxf_units(raw)
        self.assertEqual(insp_before["measurement"], 0)
        self.assertEqual(insp_before["lunits"], 2)

        out, proof = declare_dxf_units(raw, "metre")
        insp_after = inspect_dxf_units(out)
        self.assertEqual(insp_after["measurement"], 0)
        self.assertEqual(insp_after["lunits"], 2)
        self.assertEqual(insp_after["insunits_code"], 6)
        self.assertIn(b"  9\r\n$MEASUREMENT\r\n 70\r\n     0\r\n", out)
        self.assertIn(b"  9\r\n$LUNITS\r\n 70\r\n     2\r\n", out)
        self.assertTrue(proof["all_other_bytes_retained"])

    def test_line_endings_preserved_crlf_and_lf(self):
        raw_crlf = (
            b"0\r\nSECTION\r\n"
            b"2\r\nHEADER\r\n"
            b"9\r\n$ACADVER\r\n"
            b"1\r\nAC1015\r\n"
            b"0\r\nENDSEC\r\n"
            b"0\r\nEOF\r\n"
        )
        out_crlf, proof_crlf = declare_dxf_units(raw_crlf, "metre")
        self.assertIn(b"\r\n", out_crlf)
        self.assertNotIn(b"\r\r\n", out_crlf)
        self.assertNotIn(b"(?<!\r)\n", out_crlf)

        raw_lf = (
            b"0\nSECTION\n"
            b"2\nHEADER\n"
            b"9\n$ACADVER\n"
            b"1\nAC1015\n"
            b"0\nENDSEC\n"
            b"0\nEOF\n"
        )
        out_lf, proof_lf = declare_dxf_units(raw_lf, "metre")
        self.assertNotIn(b"\r", out_lf)
        self.assertIn(b"\n", out_lf)

    def test_source_byte_immutability(self):
        raw = bytearray(
            b"  0\r\nSECTION\r\n"
            b"  2\r\nHEADER\r\n"
            b"  9\r\n$ACADVER\r\n"
            b"  1\r\nAC1018\r\n"
            b"  9\r\n$INSUNITS\r\n"
            b" 70\r\n     1\r\n"
            b"  0\r\nENDSEC\r\n"
            b"  0\r\nEOF\r\n"
        )
        copy_orig = bytes(raw)
        out, proof = declare_dxf_units(raw, "metre")
        self.assertEqual(raw, copy_orig)
        self.assertIsInstance(out, bytes)

    def test_synthetic_surpac_fixture(self):
        # Synthetic Surpac 2020 export: ASCII AC1018, ANSI_936, CRLF, POLYLINE & 3 VERTEX
        fixture = (
            b"  0\r\nSECTION\r\n"
            b"  2\r\nHEADER\r\n"
            b"  9\r\n$ACADVER\r\n"
            b"  1\r\nAC1018\r\n"
            b"  9\r\n$INSUNITS\r\n"
            b" 70\r\n     1\r\n"
            b"  0\r\nENDSEC\r\n"
            b"  0\r\nSECTION\r\n"
            b"  2\r\nENTITIES\r\n"
            b"  0\r\nPOLYLINE\r\n"
            b"  8\r\n\xbf\xf3\xcc\xe5\xb1\xdf\xbd\xe7\r\n"
            b" 66\r\n     1\r\n"
            b"  0\r\nVERTEX\r\n"
            b"  8\r\n\xbf\xf3\xcc\xe5\xb1\xdf\xbd\xe7\r\n"
            b" 10\r\n100.5\r\n 20\r\n200.25\r\n 30\r\n50.0\r\n"
            b"  0\r\nVERTEX\r\n"
            b"  8\r\n\xbf\xf3\xcc\xe5\xb1\xdf\xbd\xe7\r\n"
            b" 10\r\n110.5\r\n 20\r\n210.25\r\n 30\r\n55.0\r\n"
            b"  0\r\nVERTEX\r\n"
            b"  8\r\n\xbf\xf3\xcc\xe5\xb1\xdf\xbd\xe7\r\n"
            b" 10\r\n120.5\r\n 20\r\n220.25\r\n 30\r\n60.0\r\n"
            b"  0\r\nSEQEND\r\n"
            b"  0\r\nENDSEC\r\n"
            b"  0\r\nEOF\r\n"
        )
        insp_before = inspect_dxf_units(fixture)
        self.assertEqual(insp_before["insunits_code"], 1)
        self.assertEqual(insp_before["insunits_unit"], "inch")
        self.assertEqual(insp_before["acadver"], "AC1018")

        out, proof = declare_dxf_units(fixture, "metre")
        self.assertEqual(proof["unit_code_before"], 1)
        self.assertEqual(proof["unit_code_after"], 6)
        self.assertEqual(proof["unit_declaration"], "metre")
        self.assertTrue(proof["all_other_bytes_retained"])

        # Coordinates & geometry section must remain byte-identical
        entities_marker = b"  0\r\nSECTION\r\n  2\r\nENTITIES\r\n"
        fixture_entities = fixture[fixture.index(entities_marker):]
        out_entities = out[out.index(entities_marker):]
        self.assertEqual(fixture_entities, out_entities)

    def test_refuse_duplicate_header(self):
        raw = (
            b"  0\r\nSECTION\r\n  2\r\nHEADER\r\n  9\r\n$ACADVER\r\n  1\r\nAC1018\r\n  0\r\nENDSEC\r\n"
            b"  0\r\nSECTION\r\n  2\r\nHEADER\r\n  9\r\n$ACADVER\r\n  1\r\nAC1018\r\n  0\r\nENDSEC\r\n"
            b"  0\r\nEOF\r\n"
        )
        with self.assertRaises(ValueError) as ctx:
            declare_dxf_units(raw, "metre")
        self.assertIn("Duplicate HEADER", str(ctx.exception))

    def test_refuse_duplicate_insunits(self):
        raw = (
            b"  0\r\nSECTION\r\n  2\r\nHEADER\r\n"
            b"  9\r\n$ACADVER\r\n  1\r\nAC1018\r\n"
            b"  9\r\n$INSUNITS\r\n 70\r\n1\r\n"
            b"  9\r\n$INSUNITS\r\n 70\r\n6\r\n"
            b"  0\r\nENDSEC\r\n"
            b"  0\r\nEOF\r\n"
        )
        with self.assertRaises(ValueError) as ctx:
            declare_dxf_units(raw, "metre")
        self.assertIn("Duplicate $INSUNITS", str(ctx.exception))

    def test_refuse_duplicate_acadver(self):
        raw = (
            b"  0\r\nSECTION\r\n  2\r\nHEADER\r\n"
            b"  9\r\n$ACADVER\r\n  1\r\nAC1018\r\n"
            b"  9\r\n$ACADVER\r\n  1\r\nAC1018\r\n"
            b"  0\r\nENDSEC\r\n"
            b"  0\r\nEOF\r\n"
        )
        with self.assertRaises(ValueError) as ctx:
            declare_dxf_units(raw, "metre")
        self.assertIn("Duplicate $ACADVER", str(ctx.exception))

    def test_refuse_missing_header(self):
        raw = (
            b"  0\r\nSECTION\r\n  2\r\nENTITIES\r\n  0\r\nENDSEC\r\n  0\r\nEOF\r\n"
        )
        with self.assertRaises(ValueError) as ctx:
            declare_dxf_units(raw, "metre")
        self.assertIn("exactly one HEADER section", str(ctx.exception))

    def test_refuse_missing_acadver(self):
        raw = (
            b"  0\r\nSECTION\r\n  2\r\nHEADER\r\n  0\r\nENDSEC\r\n  0\r\nEOF\r\n"
        )
        with self.assertRaises(ValueError) as ctx:
            declare_dxf_units(raw, "metre")
        self.assertIn("missing required $ACADVER", str(ctx.exception))

    def test_refuse_legacy_version(self):
        for ver in (b"AC1009", b"AC1012", b"AC1014"):
            raw = (
                b"  0\r\nSECTION\r\n  2\r\nHEADER\r\n"
                b"  9\r\n$ACADVER\r\n  1\r\n" + ver + b"\r\n"
                b"  0\r\nENDSEC\r\n"
                b"  0\r\nEOF\r\n"
            )
            with self.subTest(version=ver):
                with self.assertRaises(ValueError) as ctx:
                    declare_dxf_units(raw, "metre")
                self.assertIn("Unsupported legacy DXF version", str(ctx.exception))

    def test_refuse_unknown_version(self):
        raw = (
            b"  0\r\nSECTION\r\n  2\r\nHEADER\r\n"
            b"  9\r\n$ACADVER\r\n  1\r\nAC9999\r\n"
            b"  0\r\nENDSEC\r\n"
            b"  0\r\nEOF\r\n"
        )
        with self.assertRaises(ValueError) as ctx:
            declare_dxf_units(raw, "metre")
        self.assertIn("Unsupported or unknown DXF version", str(ctx.exception))

    def test_refuse_binary_and_nul(self):
        with self.assertRaises(ValueError) as ctx:
            declare_dxf_units(b"AutoCAD Binary DXF\r\n\x1a\x00", "metre")
        self.assertIn("Binary DXF or NUL characters", str(ctx.exception))

        raw_nul = b"0\r\nSECTION\r\n2\r\nHEADER\x00\r\n0\r\nEOF\r\n"
        with self.assertRaises(ValueError) as ctx2:
            declare_dxf_units(raw_nul, "metre")
        self.assertIn("Binary DXF or NUL characters", str(ctx2.exception))

    def test_refuse_malformed_lines_and_records(self):
        # Odd line count
        with self.assertRaises(ValueError) as ctx:
            declare_dxf_units(b"0\r\nSECTION\r\n2\r\n", "metre")
        self.assertIn("odd number of lines", str(ctx.exception))

        # Non-integer group code
        raw_bad_code = b"bad\r\nSECTION\r\n2\r\nHEADER\r\n0\r\nEOF\r\n"
        with self.assertRaises(ValueError) as ctx:
            declare_dxf_units(raw_bad_code, "metre")
        self.assertIn("non-integer group code", str(ctx.exception))

        # Missing EOF
        raw_no_eof = b"0\r\nSECTION\r\n2\r\nHEADER\r\n0\r\nENDSEC\r\n"
        with self.assertRaises(ValueError) as ctx:
            declare_dxf_units(raw_no_eof, "metre")
        self.assertIn("terminate with group code 0 and value EOF", str(ctx.exception))

        # Unclosed SECTION
        raw_unclosed = b"0\r\nSECTION\r\n2\r\nHEADER\r\n0\r\nEOF\r\n"
        with self.assertRaises(ValueError) as ctx:
            declare_dxf_units(raw_unclosed, "metre")
        self.assertIn("unclosed SECTION", str(ctx.exception))

    def test_refuse_oversize(self):
        oversized = b"0\r\n" * (MAX_DXF_SIZE // 3 + 10)
        with self.assertRaises(ValueError) as ctx:
            declare_dxf_units(oversized, "metre")
        self.assertIn("exceeds maximum allowed size", str(ctx.exception))

    def test_refuse_unsupported_unit(self):
        raw = (
            b"  0\r\nSECTION\r\n  2\r\nHEADER\r\n"
            b"  9\r\n$ACADVER\r\n  1\r\nAC1018\r\n"
            b"  0\r\nENDSEC\r\n"
            b"  0\r\nEOF\r\n"
        )
        with self.assertRaises(ValueError) as ctx:
            declare_dxf_units(raw, "lightyear")
        self.assertIn("Unknown or unsupported unit", str(ctx.exception))

        with self.assertRaises(ValueError) as ctx2:
            declare_dxf_units(raw, 99)
        self.assertIn("Unsupported unit code", str(ctx2.exception))

        with self.assertRaises(TypeError):
            declare_dxf_units(raw, 3.14)  # type: ignore

        with self.assertRaises(TypeError):
            declare_dxf_units("not-bytes", "metre")  # type: ignore


if __name__ == "__main__":
    unittest.main()
