"""Discover installed Guido declarations, including literal composite panels.

Only layout declarations are read. No source, callback or Tcl expression is
executed, and this module does not authorize a native command or module.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

from .native_form_definitions import iter_commands, parse_guido_form, MAX_SOURCE_LENGTH
from .native_tutorials import decode_source

_DECLARATION = re.compile(r'(Guido\w+)\s+([A-Za-z][A-Za-z0-9_]*)\s+\{(.*)\}\s*', re.S)
_CONTAINERS = {"GuidoForm", "GuidoPanel", "GuidoScrollPane", "GuidoTabbedPane",
               "GuidoButtonGroupPanel", "GuidoTable"}
_SENSITIVE = re.compile(r'licen[cs]e|password|credential|secret|token|environment', re.I)


def load_form(forms_dir, document_id, expected_sha256=None):
    """Return inert metadata and a hash binding every included declaration file."""
    forms_dir = Path(forms_dir).resolve()
    if not isinstance(document_id, str) or not re.fullmatch(r'Forms/[A-Za-z0-9_][A-Za-z0-9_-]{0,79}\.tcl', document_id):
        raise ValueError("Use the exact Forms/name.tcl citation returned by function_catalog query='form:keyword'")
    dependencies, total = {}, 0

    def expand_file(name, stack=()):
        nonlocal total
        if name in stack or len(stack) >= 8 or len(dependencies) >= 64:
            raise ValueError("Installed form includes are cyclic or exceed the bounded declaration reader")
        path = forms_dir / name
        if (not path.resolve().is_relative_to(forms_dir) or not path.is_file()
                or path.stat().st_size > MAX_SOURCE_LENGTH):
            raise ValueError("Installed form include is missing, redirected or unexpectedly large: " + name)
        raw = path.read_bytes()
        total += len(raw)
        if total > 4 * 1024**2:
            raise ValueError("Composite form declarations exceed4MiB")
        dependencies[name] = hashlib.sha256(raw).hexdigest()
        return expand_body(decode_source(raw), (*stack, name), top=True)

    def expand_body(text, stack, *, top=False):
        parts = []
        for _, command in iter_commands(text):
            include = re.fullmatch(r'GuidoScript\s+"?forms/([A-Za-z0-9_][A-Za-z0-9_-]{0,79}\.tcl)"?\s*', command)
            if include and not top:
                parts.append(expand_file(include[1], stack))
                continue
            declaration = _DECLARATION.fullmatch(command)
            if declaration:
                widget, name, body = declaration.groups()
                if widget in _CONTAINERS:
                    body = expand_body(body, stack)
                parts.append(widget + " " + name + " {\n" + body + "\n}")
            elif not top:
                # Options remain opaque data for the inert parser. Procedures,
                # callbacks and dynamic includes cannot introduce more fields.
                parts.append(command)
        return "\n".join(parts)

    expanded = expand_file(document_id.removeprefix("Forms/"))
    manifest = sorted(dependencies.items())
    digest = hashlib.sha256(json.dumps(manifest, separators=(",", ":")).encode()).hexdigest()
    if expected_sha256 is not None and digest != expected_sha256:
        raise ValueError("Installed composite form changed; rediscover its citation before invoking")
    definition = parse_guido_form(expanded)
    if not definition.get("form_id") or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,79}', definition["form_id"]):
        raise ValueError("The selected installed file has no eligible literal GuidoForm declaration")
    excluded = sorted(name for name in definition["fields"] if _SENSITIVE.search(name))
    definition["fields"] = {name: field for name, field in definition["fields"].items() if name not in excluded}
    definition["literal_parameters_available"] = True
    receipt = dict(document_id=document_id, source_sha256=digest,
                   source_kind="INSTALLED_FORM_DECLARATIONS", source_hash_scope="ROOT_AND_LITERAL_INCLUDES",
                   dependencies=[dict(document_id="Forms/" + name, sha256=sha) for name, sha in manifest],
                   excluded_administrative_fields=excluded,
                   association="CALLER_SELECTED_DECLARATION_NOT_NATIVE_EXECUTION_PROOF")
    return definition, receipt


def search_forms(forms_dir, query, limit, offset, expected_sha256=None):
    """Use filename keywords to find version-bound form citations, without launching Surpac."""
    forms_dir = Path(forms_dir)
    files = sorted(forms_dir.glob("*.tcl"))
    if len(files) > 5000:
        raise ValueError("Installed form inventory exceeds5000 files")
    words = query.upper().split()
    candidates = [path for path in files if all(word in path.stem.upper() for word in words)]
    manifest, total = [], 0
    for path in candidates:
        if not path.resolve().is_relative_to(forms_dir.resolve()) or path.stat().st_size > MAX_SOURCE_LENGTH:
            raise ValueError("Installed form candidate is redirected or unexpectedly large")
        raw = path.read_bytes()
        total += len(raw)
        if total > 64 * 1024**2:
            raise ValueError("Narrow the installed form filename query below64MiB")
        manifest.append((path.name, hashlib.sha256(raw).hexdigest()))
    digest = hashlib.sha256(json.dumps(manifest, separators=(",", ":")).encode()).hexdigest()
    if expected_sha256 is not None and digest != expected_sha256:
        raise ValueError("Installed form search changed; restart from the first page")
    matches = []
    for path in candidates[offset:offset + limit]:
        document_id = "Forms/" + path.name
        try:
            definition, receipt = load_form(forms_dir, document_id)
            matches.append(dict(form_id=definition["form_id"], label=definition.get("label"),
                                parameter_source={key: receipt[key] for key in ("document_id", "source_sha256")},
                                fields=len(definition["fields"]), tables=len(definition["tables"]),
                                includes=len(receipt["dependencies"]),
                                status="DECLARATION_NOT_COMMAND_OR_EXECUTION_PROOF"))
        except ValueError as error:
            matches.append(dict(document_id=document_id, error=str(error)))
    next_offset = offset + len(matches) if offset + len(matches) < len(candidates) else None
    return dict(catalog_kind="INSTALLED_FORM_DECLARATIONS", catalog_sha256=digest,
                matches=matches, total_matches=len(candidates), offset=offset, returned_count=len(matches),
                next_offset=next_offset, truncated=next_offset is not None,
                next_action="Use an exact native function name with parameter_source from a matching form. The citation declares literal inputs only; it does not authorize a command, run callbacks, or prove a module is licensed. Begin interactively and verify the actual form and outputs.")
