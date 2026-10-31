"""DXF unit metadata inspection and declaration according to fixed contract."""
from __future__ import annotations

import hashlib
from typing import Any

__all__ = [
    "declare_dxf_units",
    "inspect_dxf_units",
    "CANONICAL_UNITS",
    "MAX_DXF_SIZE",
    "KNOWN_ACADVER",
]

MAX_DXF_SIZE: int = 32 * 1024 * 1024  # 32 MiB

CANONICAL_UNITS: dict[int, str] = {
    0: "unitless",
    1: "inch",
    2: "foot",
    4: "millimetre",
    5: "centimetre",
    6: "metre",
    7: "kilometre",
}

CODE_BY_CANONICAL_NAME: dict[str, int] = {v: k for k, v in CANONICAL_UNITS.items()}

SUPPORTED_UNIT_ALIASES: dict[str, int] = {
    "unitless": 0,
    "none": 0,
    "unspecified": 0,
    "inch": 1,
    "inches": 1,
    "in": 1,
    "foot": 2,
    "feet": 2,
    "ft": 2,
    "millimetre": 4,
    "millimetres": 4,
    "millimeter": 4,
    "millimeters": 4,
    "mm": 4,
    "centimetre": 5,
    "centimetres": 5,
    "centimeter": 5,
    "centimeters": 5,
    "cm": 5,
    "metre": 6,
    "metres": 6,
    "meter": 6,
    "meters": 6,
    "m": 6,
    "kilometre": 7,
    "kilometres": 7,
    "kilometer": 7,
    "kilometers": 7,
    "km": 7,
}

AUTOCAD_ALL_UNITS: dict[int, str] = {
    0: "unitless",
    1: "inch",
    2: "foot",
    3: "mile",
    4: "millimetre",
    5: "centimetre",
    6: "metre",
    7: "kilometre",
    8: "microinch",
    9: "mil",
    10: "yard",
    11: "angstrom",
    12: "nanometre",
    13: "micrometre",
    14: "decimetre",
    15: "decametre",
    16: "hectometre",
    17: "gigametre",
    18: "astronomical_unit",
    19: "light_year",
    20: "parsec",
    21: "us_survey_foot",
    22: "us_survey_inch",
    23: "us_survey_yard",
    24: "us_survey_mile",
}

KNOWN_ACADVER: dict[str, str] = {
    "AC1015": "AutoCAD 2000",
    "AC1018": "AutoCAD 2004",
    "AC1021": "AutoCAD 2007",
    "AC1024": "AutoCAD 2010",
    "AC1027": "AutoCAD 2013",
    "AC1032": "AutoCAD 2018",
}

LEGACY_ACADVER: set[str] = {
    "MC0.0", "AC1.2", "AC1.4", "AC1.50", "AC2.10", "AC2.21", "AC2.22",
    "AC1001", "AC1002", "AC1003", "AC1004", "AC1006", "AC1009", "AC1012", "AC1014",
}


def _detect_line_ending(raw: bytes) -> bytes:
    if b"\r\n" in raw:
        return b"\r\n"
    elif b"\n" in raw:
        return b"\n"
    elif b"\r" in raw:
        return b"\r"
    return b"\r\n"


def _normalize_target_unit(unit: str | int) -> tuple[int, str]:
    if isinstance(unit, int):
        if unit in CANONICAL_UNITS:
            return unit, CANONICAL_UNITS[unit]
        supported = ", ".join(f"{k} ({v})" for k, v in sorted(CANONICAL_UNITS.items()))
        raise ValueError(f"Unsupported unit code: {unit}. Supported unit codes: {supported}")
    if not isinstance(unit, str):
        raise TypeError(f"unit must be a string or integer, got {type(unit).__name__}")
    cleaned = unit.strip().lower()
    if cleaned in SUPPORTED_UNIT_ALIASES:
        code = SUPPORTED_UNIT_ALIASES[cleaned]
        return code, CANONICAL_UNITS[code]
    if cleaned.isdigit():
        val = int(cleaned)
        if val in CANONICAL_UNITS:
            return val, CANONICAL_UNITS[val]
    supported_names = ", ".join(sorted(CODE_BY_CANONICAL_NAME.keys()))
    raise ValueError(f"Unknown or unsupported unit: {unit!r}. Supported units: {supported_names}")


def _parse_dxf(raw: bytes) -> dict[str, Any]:
    if len(raw) > MAX_DXF_SIZE:
        raise ValueError(
            f"DXF size {len(raw)} bytes exceeds maximum allowed size of 32 MiB ({MAX_DXF_SIZE} bytes)"
        )
    if not raw:
        raise ValueError("Malformed DXF: input is empty")
    if b"\x00" in raw or raw.startswith(b"AutoCAD Binary DXF"):
        raise ValueError("Binary DXF or NUL characters detected; only ASCII DXF is supported")

    raw_lines = raw.splitlines(keepends=True)
    if len(raw_lines) % 2 != 0:
        raise ValueError(
            f"Malformed DXF: odd number of lines ({len(raw_lines)}). "
            f"ASCII DXF requires even group-code and value line pairs."
        )

    line_offsets: list[tuple[int, int]] = []
    curr = 0
    for line in raw_lines:
        end = curr + len(line)
        line_offsets.append((curr, end))
        curr = end

    # Validate group code integers and construct record list
    records: list[tuple[int, bytes, int, int]] = []
    num_pairs = len(raw_lines) // 2
    for k in range(num_pairs):
        code_idx = 2 * k
        val_idx = 2 * k + 1
        code_bytes = raw_lines[code_idx]
        val_bytes = raw_lines[val_idx]
        code_str = code_bytes.strip()
        try:
            code = int(code_str)
        except ValueError:
            raise ValueError(
                f"Malformed DXF: non-integer group code {code_str!r} at line {code_idx + 1}"
            )
        records.append((code, val_bytes, code_idx, val_idx))

    # Check final EOF record
    last_code, last_val, last_code_line, _ = records[-1]
    if last_code != 0 or last_val.strip().upper() != b"EOF":
        raise ValueError(
            f"Malformed DXF: file must terminate with group code 0 and value EOF, "
            f"found code {last_code} value {last_val.strip()!r} at line {last_code_line + 1}"
        )

    in_section = False
    current_section_name: bytes | None = None
    header_count = 0
    header_start_line: int | None = None
    header_endsec_line: int | None = None
    acadver: str | None = None
    acadver_g9_line_idx: int | None = None
    insunits_entries: list[dict[str, Any]] = []
    measurement: int | None = None
    lunits: int | None = None

    i = 0
    num_records = len(records)
    while i < num_records:
        code, val_bytes, code_line_idx, val_line_idx = records[i]
        val_clean = val_bytes.strip()
        val_upper = val_clean.upper()

        if code == 0:
            if val_upper == b"SECTION":
                if in_section:
                    raise ValueError(
                        f"Malformed DXF: nested SECTION encountered at line {code_line_idx + 1}"
                    )
                in_section = True
                i += 1
                if i >= num_records:
                    raise ValueError("Malformed DXF: unexpected EOF immediately following SECTION")
                sec_code, sec_val_bytes, sec_code_line_idx, _ = records[i]
                if sec_code != 2:
                    raise ValueError(
                        f"Malformed DXF: SECTION must be followed by group code 2 section name, "
                        f"found group code {sec_code} at line {sec_code_line_idx + 1}"
                    )
                current_section_name = sec_val_bytes.strip().upper()
                if current_section_name == b"HEADER":
                    header_count += 1
                    if header_count > 1:
                        raise ValueError(f"Duplicate HEADER sections found in DXF ({header_count} occurrences)")
                    header_start_line = code_line_idx
                i += 1
                continue

            elif val_upper == b"ENDSEC":
                if not in_section:
                    raise ValueError(
                        f"Malformed DXF: ENDSEC outside of any SECTION at line {code_line_idx + 1}"
                    )
                if current_section_name == b"HEADER":
                    header_endsec_line = code_line_idx
                in_section = False
                current_section_name = None
                i += 1
                continue

            elif val_upper == b"EOF":
                if i != num_records - 1:
                    raise ValueError(
                        f"Malformed DXF: EOF record found before end of file at line {code_line_idx + 1}"
                    )
                i += 1
                continue

        if in_section and current_section_name == b"HEADER":
            if code == 9:
                var_name = val_upper
                if var_name == b"$ACADVER":
                    if acadver is not None:
                        raise ValueError("Duplicate $ACADVER variable in DXF HEADER")
                    acadver_g9_line_idx = code_line_idx
                    i += 1
                    if i >= num_records:
                        raise ValueError("Malformed DXF: unexpected EOF following $ACADVER")
                    ver_code, ver_val_bytes, ver_code_line_idx, _ = records[i]
                    if ver_code != 1:
                        raise ValueError(
                            f"Malformed DXF: $ACADVER must be followed by group code 1, "
                            f"found {ver_code} at line {ver_code_line_idx + 1}"
                        )
                    acadver = ver_val_bytes.strip().decode("ascii", errors="replace").upper()
                    i += 1
                    continue
                elif var_name == b"$INSUNITS":
                    g9_code_line = code_line_idx
                    g9_val_line = val_line_idx
                    i += 1
                    if i >= num_records:
                        raise ValueError("Malformed DXF: unexpected EOF following $INSUNITS")
                    g70_code, g70_val_bytes, g70_code_line_idx, g70_val_line_idx = records[i]
                    if g70_code != 70:
                        raise ValueError(
                            f"Malformed DXF: $INSUNITS must be followed by group code 70, "
                            f"found {g70_code} at line {g70_code_line_idx + 1}"
                        )
                    g70_str = g70_val_bytes.strip()
                    try:
                        ins_val = int(g70_str)
                    except ValueError:
                        raise ValueError(
                            f"Malformed DXF: $INSUNITS group 70 value must be an integer, "
                            f"found {g70_str!r} at line {g70_val_line_idx + 1}"
                        )
                    insunits_entries.append({
                        "group9_code_line": g9_code_line,
                        "group9_val_line": g9_val_line,
                        "group70_code_line": g70_code_line_idx,
                        "group70_val_line": g70_val_line_idx,
                        "code": ins_val,
                        "raw_val": g70_val_bytes,
                    })
                    i += 1
                    continue
                elif var_name == b"$MEASUREMENT":
                    i += 1
                    if i < num_records:
                        m_code, m_val_bytes, _, _ = records[i]
                        if m_code == 70:
                            try:
                                measurement = int(m_val_bytes.strip())
                            except ValueError:
                                pass
                    i += 1
                    continue
                elif var_name == b"$LUNITS":
                    i += 1
                    if i < num_records:
                        lu_code, lu_val_bytes, _, _ = records[i]
                        if lu_code == 70:
                            try:
                                lunits = int(lu_val_bytes.strip())
                            except ValueError:
                                pass
                    i += 1
                    continue

        i += 1

    if in_section:
        raise ValueError("Malformed DXF: unclosed SECTION at end of file")
    if header_count == 0:
        raise ValueError("DXF file must contain exactly one HEADER section (found 0)")
    if header_count > 1:
        raise ValueError(f"Duplicate HEADER sections found in DXF ({header_count} occurrences)")
    if header_endsec_line is None:
        raise ValueError("Malformed DXF: HEADER section missing ENDSEC")
    if acadver is None:
        raise ValueError("DXF HEADER section missing required $ACADVER variable")

    if acadver in LEGACY_ACADVER or (acadver.startswith("AC") and len(acadver) == 6 and acadver < "AC1015"):
        raise ValueError(
            f"Unsupported legacy DXF version {acadver!r}; requires known ACADVER >= AC1015"
        )
    if acadver not in KNOWN_ACADVER:
        supported_vers = ", ".join(sorted(KNOWN_ACADVER.keys()))
        raise ValueError(
            f"Unsupported or unknown DXF version {acadver!r}; requires known ACADVER >= AC1015 ({supported_vers})"
        )

    if len(insunits_entries) > 1:
        raise ValueError(
            f"Duplicate $INSUNITS variable in DXF HEADER ({len(insunits_entries)} occurrences)"
        )

    file_nl = _detect_line_ending(raw)
    nl_str = "\r\n" if file_nl == b"\r\n" else "\n"

    return {
        "raw_lines": raw_lines,
        "line_offsets": line_offsets,
        "line_ending": file_nl,
        "line_ending_str": nl_str,
        "acadver": acadver,
        "acadver_g9_line_idx": acadver_g9_line_idx,
        "header_start_line": header_start_line,
        "header_endsec_line": header_endsec_line,
        "insunits_entry": insunits_entries[0] if insunits_entries else None,
        "measurement": measurement,
        "lunits": lunits,
    }


def inspect_dxf_units(raw: bytes) -> dict[str, Any]:
    """Inspect DXF metadata and INSUNITS setting without mutating input."""
    if not isinstance(raw, (bytes, bytearray)):
        raise TypeError(f"raw must be bytes, got {type(raw).__name__}")
    raw_bytes = bytes(raw)
    parsed = _parse_dxf(raw_bytes)
    entry = parsed["insunits_entry"]
    has_ins = entry is not None
    code = entry["code"] if has_ins else None

    unit_name = None
    if code is not None:
        if code in CANONICAL_UNITS:
            unit_name = CANONICAL_UNITS[code]
        elif code in AUTOCAD_ALL_UNITS:
            unit_name = AUTOCAD_ALL_UNITS[code]
        else:
            unit_name = f"code_{code}"

    return {
        "has_insunits": has_ins,
        "insunits_code": code,
        "insunits_unit": unit_name,
        "unit_code": code,
        "unit": unit_name,
        "acadver": parsed["acadver"],
        "sha256": hashlib.sha256(raw_bytes).hexdigest(),
        "size_bytes": len(raw_bytes),
        "line_ending": parsed["line_ending_str"],
        "measurement": parsed["measurement"],
        "lunits": parsed["lunits"],
    }


def declare_dxf_units(raw: bytes, unit: str | int) -> tuple[bytes, dict[str, Any]]:
    """Declare DXF unit metadata in HEADER $INSUNITS.

    Returns (output_bytes, proof_dict).
    """
    if not isinstance(raw, (bytes, bytearray)):
        raise TypeError(f"raw must be bytes, got {type(raw).__name__}")
    raw_bytes = bytes(raw)
    target_code, target_unit_name = _normalize_target_unit(unit)
    parsed = _parse_dxf(raw_bytes)

    orig_sha = hashlib.sha256(raw_bytes).hexdigest()
    entry = parsed["insunits_entry"]

    if entry is not None and entry["code"] == target_code:
        # Already correct
        output_bytes = raw_bytes
        old_code = target_code
        inserted = False
        changed = False
        val_idx = entry["group70_val_line"]
        entry_start = parsed["line_offsets"][val_idx][0]
        entry_end = parsed["line_offsets"][val_idx][1]
        orig_bytes = entry["raw_val"]
        new_bytes = entry["raw_val"]
    elif entry is not None:
        # Present with different value: modify group 70 value line
        old_code = entry["code"]
        inserted = False
        changed = True
        val_idx = entry["group70_val_line"]
        orig_line = parsed["raw_lines"][val_idx]
        line_nl = _detect_line_ending(orig_line)
        has_lead = orig_line.startswith(b" ")
        field_len = len(orig_line.rstrip(b"\r\n"))
        if has_lead and field_len > len(str(target_code)):
            new_line = f"{target_code:>{field_len}}".encode("ascii") + line_nl
        else:
            new_line = f"{target_code}".encode("ascii") + line_nl
        entry_start = parsed["line_offsets"][val_idx][0]
        entry_end = parsed["line_offsets"][val_idx][1]
        orig_bytes = orig_line
        new_bytes = new_line
        output_bytes = raw_bytes[:entry_start] + new_line + raw_bytes[entry_end:]
    else:
        # Absent: insert inside HEADER immediately before ENDSEC
        old_code = None
        inserted = True
        changed = True
        endsec_line = parsed["header_endsec_line"]
        insertion_offset = parsed["line_offsets"][endsec_line][0]
        entry_start = insertion_offset
        entry_end = insertion_offset
        orig_bytes = b""

        file_nl = parsed["line_ending"]
        g9_sample = parsed["raw_lines"][parsed["acadver_g9_line_idx"]]
        if g9_sample.startswith(b" "):
            g9_bytes = b"  9" + file_nl
            g70_bytes = b" 70" + file_nl
            val_bytes = f"{target_code:>6}".encode("ascii") + file_nl
        else:
            g9_bytes = b"9" + file_nl
            g70_bytes = b"70" + file_nl
            val_bytes = f"{target_code}".encode("ascii") + file_nl

        new_bytes = g9_bytes + b"$INSUNITS" + file_nl + g70_bytes + val_bytes
        output_bytes = raw_bytes[:insertion_offset] + new_bytes + raw_bytes[insertion_offset:]

    prefix_retained = (output_bytes[:entry_start] == raw_bytes[:entry_start])
    suffix_retained = (output_bytes[entry_start + len(new_bytes):] == raw_bytes[entry_end:])
    all_other_bytes_retained = prefix_retained and suffix_retained
    output_sha = hashlib.sha256(output_bytes).hexdigest()

    proof: dict[str, Any] = {
        "unit_code_before": old_code,
        "unit_code_after": target_code,
        "unit_declaration": target_unit_name,
        "unit_before": CANONICAL_UNITS.get(old_code) if old_code is not None else None,
        "unit_after": target_unit_name,
        "original_sha256": orig_sha,
        "output_sha256": output_sha,
        "insunits_inserted": inserted,
        "insunits_changed": changed,
        "entry_start_offset": entry_start,
        "entry_original_end_offset": entry_end,
        "entry_output_end_offset": entry_start + len(new_bytes),
        "entry_original_bytes": orig_bytes,
        "entry_new_bytes": new_bytes,
        "prefix_retained": prefix_retained,
        "suffix_retained": suffix_retained,
        "all_other_bytes_retained": all_other_bytes_retained,
        "acadver": parsed["acadver"],
    }
    return output_bytes, proof
