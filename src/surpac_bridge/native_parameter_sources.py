"""Read data definitions from hash-pinned installed help; never evaluate Tcl."""
from __future__ import annotations

import hashlib
from pathlib import Path
import re

from .help_library import HelpLibrary, read_html_file, CleanHTMLParser
from .runtime import surpac_executable

_IDENTIFIER = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
_ASSIGNMENT = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\s*=\s*")


def _group(text, start):
    if start >= len(text) or text[start] != "{":
        raise ValueError("Official parameter example has an unsupported aggregate")
    depth, quoted, index = 1, False, start + 1
    while index < len(text):
        char = text[index]
        if char == "\\":
            index += 2
            continue
        if char == '"':
            quoted = not quoted
        elif not quoted:
            if char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    return text[start + 1:index], index + 1
        index += 1
    raise ValueError("Official parameter example has an incomplete aggregate")


def _merge(target, key, value):
    if key in target and target[key] != value:
        raise ValueError("Ambiguous parameter definitions in this help document: " + key)
    target[key] = value


def _definitions(body, specs, form=None):
    """Read only literal assignment/table/form declarations, not script behavior."""
    index = 0
    while index < len(body):
        match = _ASSIGNMENT.search(body, index)
        if not match:
            break
        key, start = match[1], match.end()
        index = start
        target = specs["parameters"] if form is None else specs["forms"].setdefault(form, {})
        table = re.match(r"table\s*\{", body[start:])
        if table:
            columns, after = _group(body, start + table.end() - 1)
            columns = columns.split()
            if (not columns or len(columns) > 64 or len(set(columns)) != len(columns)
                    or any(not _IDENTIFIER.fullmatch(column) for column in columns)):
                raise ValueError("Official table example needs unique literal column names")
            while after < len(body) and body[after].isspace():
                after += 1
            _, index = _group(body, after)
            if not key.startswith("_"):
                _merge(target, key, {"columns": columns})
        elif start < len(body) and body[start] == "{":
            aggregate, index = _group(body, start)
            if form is None and re.fullmatch(r"frm\d+", key):
                position = 0
                while position < len(aggregate):
                    while position < len(aggregate) and aggregate[position].isspace():
                        position += 1
                    if position == len(aggregate):
                        break
                    fields, position = _group(aggregate, position)
                    _definitions(fields, specs, key)
        else:
            # Skip a scalar value as a word; its actual value is not trusted or used.
            if start < len(body) and body[start] == '"':
                index = start + 1
                while index < len(body):
                    if body[index] == "\\":
                        index += 2
                    elif body[index] == '"':
                        index += 1
                        break
                    else:
                        index += 1
            else:
                word = re.match(r"\S*", body[start:])
                index = start + max(1, word.end())
            if not key.startswith("_"):
                _merge(target, key, "scalar")


def extract_parameter_specs(text, function_name):
    """Extract this exact command's example fields; conflicting examples refuse."""
    if not isinstance(text, str) or len(text.encode("utf8")) > 2 * 1024 * 1024:
        raise ValueError("Use one bounded installed official help document")
    if not isinstance(function_name, str) or not function_name:
        raise ValueError("Use an exact installed native function name")
    pattern = re.compile(r'(?i:SclFunction)\s+"' + re.escape(function_name) + r'"\s*\{')
    specs, count = {"parameters": {}, "forms": {}}, 0
    for match in pattern.finditer(text):
        body, _ = _group(text, match.end() - 1)
        _definitions(body, specs)
        count += 1
        if count > 100:
            raise ValueError("Select a more focused official function example")
    if not count:
        raise ValueError("This document has no literal SclFunction example for " + function_name)
    return specs


def _load_help_source(root, source, library):
    """Validate the existing help citation, then read those same original bytes."""
    if not isinstance(source, dict) or set(source) != {"document_id", "source_sha256"}:
        raise ValueError("Supply an installed help source with document_id and source_sha256")
    expected = source["source_sha256"]
    if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise ValueError("Use the exact SHA256 returned by the official help tool")
    if library is None:
        help_root = surpac_executable(Path(root)).parents[2] / "share/refman/english"
        library = HelpLibrary(root, help_root, version="Surpac 2020")
    citation = library.read(source["document_id"], start_line=1, max_lines=1, expected_sha256=expected)
    path = Path(citation["source_path"])
    if path.stat().st_size > 2 * 1024 * 1024:
        raise ValueError("Official parameter source is unexpectedly large")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("Official parameter source changed during validation; rediscover it")
    receipt = {key: citation[key] for key in ("document_id", "relative_path", "source_sha256")}
    if citation.get("source_kind") == "INSTALLED_TUTORIAL_TCL":
        from .native_tutorials import decode_source, literal_examples
        examples = list(literal_examples(decode_source(raw)))
        # Supply only the actually declared literal calls to the existing example
        # parser. Comments, quoted data and dynamic script blocks stay opaque.
        text = "\n".join('SclFunction "' + e["function_name"] + '" {' + e["body"] + '}' for e in examples)
        receipt["source_kind"] = "INSTALLED_TUTORIAL_TCL"
        return text, receipt
    return read_html_file(path, raw_bytes=raw), receipt


def load_command_source(root, function_name, source, *, library=None):
    """Admit an exact documented native command, never a prose-mentioned name.

    This evidence establishes the command name only. It does not declare form
    fields, evaluate help examples, or replace native execution/readback checks.
    """
    if not isinstance(function_name, str) or not re.fullmatch(r'[A-Z0-9][A-Z0-9 _/().-]{0,119}', function_name):
        raise ValueError('Use an exact literal uppercase native command')
    text, receipt = _load_help_source(root, source, library)
    if receipt.get("source_kind") == "INSTALLED_TUTORIAL_TCL":
        from .native_tutorials import literal_examples
        if any(example["function_name"] == function_name for example in literal_examples(text)):
            return dict(receipt, function_name=function_name, source="INSTALLED_TUTORIAL_COMMAND",
                        evidence_kind="LITERAL_SCLFUNCTION")
        raise ValueError("This installed tutorial has no literal example of the exact requested command")
    parser = CleanHTMLParser()
    parser.feed(text)
    parser.close()
    lines = parser.lines
    chooser = re.compile(r'(?i)^(?:In\s+the\s+)?Function\s+Chooser\s*,?\s*(?:type|enter)\s+(.+?)\s+and\s+press\s+(?:ENTER|RETURN)\b')
    for index, line in enumerate(lines):
        line = line.strip()
        match = re.fullmatch(r'(?i:Function\s+Name)\s*:\s*(.*)', line)
        if match:
            candidate = match[1].strip()
            if not candidate:
                candidate = next((item.strip() for item in lines[index+1:] if item.strip()), '')
            kind = 'FUNCTION_NAME'
        else:
            match = chooser.match(line)
            candidate = match[1].strip() if match else ''
            kind = 'FUNCTION_CHOOSER'
        if candidate == function_name:
            return dict(receipt, function_name=function_name, source='INSTALLED_OFFICIAL_HELP_COMMAND',
                        evidence_kind=kind, line=index+1)
    raise ValueError('This installed passage does not document the exact requested native command')


def load_parameter_specs(root, function_name, source, *, library=None):
    """Validate the existing help citation, then read those same original bytes."""
    text, receipt = _load_help_source(root, source, library)
    specs = extract_parameter_specs(text, function_name)
    receipt.update(function_name=function_name, source=receipt.get("source_kind", "INSTALLED_OFFICIAL_HELP"))
    return specs, receipt
