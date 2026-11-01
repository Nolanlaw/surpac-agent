"""Discover literal native record fields in installed legacy Guido callbacks.

This reads the data contract, not the callback implementation. Only known Tcl
script containers are traversed. Quoted labels, data variables and unknown
commands cannot introduce declarations. No Tcl interpreter is used.
"""
from __future__ import annotations

import re

from .native_form_definitions import iter_commands, MAX_SOURCE_LENGTH

IDENT = r"[A-Za-z][A-Za-z0-9_]*"
INDEX = r"(?:\$[A-Za-z_][A-Za-z0-9_]*|[0-9]{1,4})"
RECORD = re.compile(rf"^({IDENT})\({INDEX}\)\.({IDENT})$")
READ = re.compile(
    rf'^set\s+[A-Za-z_][A-Za-z0-9_]*\s+\[(\$[A-Za-z_][A-Za-z0-9_]*)'
    rf'\s+(numberInputFields|readInputField)\s+"([^"\\\r\n]+)"\]\s*$'
)
WRITE = re.compile(
    r'^\$[A-Za-z_][A-Za-z0-9_]*\s+writeOutputField\s+"([^"\\\r\n]+)"\s+'
)


def _words(command):
    """Return (kind, raw content, offset) for the literal script-container subset."""
    result, i = [], 0
    while i < len(command):
        if command[i].isspace():
            i += 1
            continue
        start = i
        if command[i] == "{":
            depth, i = 1, i + 1
            begin = i
            while i < len(command) and depth:
                if command[i] == "\\":
                    i += 2
                    continue
                depth += (command[i] == "{") - (command[i] == "}")
                i += 1
            if depth:
                raise ValueError("Incomplete legacy callback")
            result.append(("body", command[begin:i - 1], begin))
        elif command[i] == '"':
            i += 1
            begin = i
            while i < len(command) and command[i] != '"':
                i += 2 if command[i] == "\\" else 1
            if i >= len(command):
                raise ValueError("Incomplete legacy callback string")
            result.append(("string", command[begin:i], begin))
            i += 1
        else:
            # Containers used here have bare command/argument words. A command
            # substitution can contain spaces, so leave unknown commands opaque.
            while i < len(command) and not command[i].isspace():
                i += 1
            result.append(("word", command[start:i], start))
        if i < len(command) and not command[i].isspace():
            return []
    return result


def parse_legacy_record_fields(text):
    if not isinstance(text, str) or len(text) > MAX_SOURCE_LENGTH:
        raise ValueError("Use bounded installed legacy form text")
    reads, writes, counts, counters = {}, {}, {}, {}
    containers_seen = 0

    def walk(body, first_line=1, depth=0):
        nonlocal containers_seen
        if depth > 32:
            raise ValueError("Legacy callback nesting exceeds32")
        issues = []
        for local_line, command in iter_commands(body, issues):
            containers_seen += 1
            if containers_seen > 30000:
                raise ValueError("Legacy callback command bound exceeded")
            line = first_line + local_line - 1
            match = READ.fullmatch(command)
            if match:
                method, name = match[2], match[3]
                if method == "numberInputFields" and re.fullmatch(IDENT, name):
                    counts[name] = line
                else:
                    field = RECORD.fullmatch(name)
                    if field:
                        reads.setdefault(field[1], {})[field[2]] = line
                continue
            match = WRITE.match(command)
            if match:
                name = match[1]
                marker = re.fullmatch(rf"GuidoTableRowCounter\.({IDENT})", name)
                field = RECORD.fullmatch(name)
                if marker:
                    counters[marker[1]] = line
                elif field:
                    writes.setdefault(field[1], {})[field[2]] = line
                continue
            if not re.match(r"(?:proc|for|foreach|while|if|switch)(?:\s|$)", command):
                continue
            words = _words(command)
            if not words:
                continue
            name, scripts = words[0][1], []
            if name == "proc" and len(words) == 4 and words[2][0] == "body":
                scripts = [words[3]]
            elif name == "for" and len(words) == 5:
                scripts = [words[4]]
            elif name in {"foreach", "while"} and len(words) >= 3:
                scripts = [words[-1]]
            elif name == "if":
                pos = 1
                while pos < len(words):
                    if words[pos][1] in {"elseif", "then"}:
                        pos += 1
                        continue
                    if words[pos][1] == "else":
                        if pos + 1 < len(words):
                            scripts.append(words[pos + 1])
                        break
                    if pos + 1 >= len(words):
                        break
                    scripts.append(words[pos + 1])
                    pos += 2
            elif name == "switch" and words[-1][0] == "body":
                cases = _words(words[-1][1])
                scripts = [
                    (kind, value, words[-1][2] + offset)
                    for kind, value, offset in cases[1::2]
                ]
            for kind, script, offset in scripts:
                if kind == "body":
                    walk(script, line + command[:offset].count("\n"), depth + 1)
        if issues:
            raise ValueError("Incomplete legacy callback source")

    walk(text)
    output = {}
    # A record needs BOTH the input row count and output row-count marker, plus
    # a literal input field. Literal output leaf names are authoritative even
    # when the corresponding input is a bounded UI loop such as opt$i_field.
    for name in sorted(set(counts) & set(counters) & set(reads) & set(writes)):
        fields = writes[name]
        if len(fields) > 100 or len(output) >= 64:
            raise ValueError("Legacy record/field bound exceeded")
        output[name] = dict(
            record_fields={key: "scalar" for key in sorted(fields)},
            record_action=False,
            evidence=dict(input_count_line=counts[name], output_count_line=counters[name],
                          literal_input_fields=reads[name], literal_output_fields=fields),
            inference_scope="Literal installed read/write contract; callback conditions are not evaluated",
        )
    return output
