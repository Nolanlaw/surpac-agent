"""Read installed tutorial examples without executing or distributing vendor Tcl."""
from __future__ import annotations

import hashlib
from pathlib import Path, PurePosixPath
import re

from .native_form_definitions import iter_commands

MAX_BYTES = 1024 * 1024
PREFIX = "Tutorials/"


def decode_source(raw):
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("gb18030")


def literal_examples(text, issues=None):
    """Yield top-level literal SclFunction calls, excluding comments/string data.

    Shipped tutorials use direct calls or ``set status [ SclFunction ... ]``.
    Procedures, loops and computed names remain opaque. This is source evidence,
    never a claim that a script or its native function has been executed.
    """
    from .native_parameter_sources import _group
    direct = re.compile(r'^SclFunction\s+"([A-Z0-9][A-Z0-9 _/().-]{0,119})"\s*\{')
    assigned = re.compile(r'^set\s+[A-Za-z_][A-Za-z0-9_]*\s+\[\s*SclFunction\s+"([A-Z0-9][A-Z0-9 _/().-]{0,119})"\s*\{')
    for line, command in iter_commands(text, issues):
        command = re.sub(r"\\\r?\n[ \t]*", " ", command)
        match = direct.match(command) or assigned.match(command)
        if not match:
            continue
        try:
            body, end = _group(command, match.end() - 1)
        except ValueError as error:
            if issues is not None:
                issues.append(dict(line=line, reason=str(error)))
            continue
        if command[end:].strip() != ("]" if assigned.match(command) else ""):
            continue
        yield dict(line=line, function_name=match[1], body=body)


class NativeTutorialLibrary:
    def __init__(self, root, version):
        self.root = Path(root).resolve() if root else None
        self.version = version

    def _path(self, document_id):
        if not isinstance(document_id, str) or not document_id.startswith(PREFIX):
            raise ValueError("Use the exact Tutorials/ document ID returned by search")
        relative = PurePosixPath(document_id[len(PREFIX):])
        if (not self.root or relative.is_absolute() or ".." in relative.parts or ":" in str(relative)
                or "\\" in str(relative) or relative.suffix.lower() != ".tcl"):
            raise ValueError("Tutorial citation must remain within the installed tutorial directory")
        path = (self.root / str(relative)).resolve()
        if not path.is_relative_to(self.root):
            raise ValueError("Tutorial source is redirected outside its installed directory")
        return path

    def _read(self, path):
        if not path.is_file():
            raise FileNotFoundError("Installed tutorial source is no longer available")
        with path.open("rb") as stream:
            raw = stream.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError("Select a tutorial smaller than 1MiB")
        return raw, decode_source(raw)

    def search(self, query, limit=5):
        if not isinstance(query, str) or not query.strip() or len(query) > 240:
            raise ValueError("Use a short tutorial query or canonical native function name")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("Use a tutorial result limit in 1..100")
        tokens = re.findall(r"[\w]+", query.casefold())
        hits, issues = [], []
        files = sorted(self.root.rglob("*.tcl")) if self.root and self.root.is_dir() else []
        if len(files) > 5000:
            raise ValueError("Installed tutorial directory exceeds the bounded source inventory")
        for original in files:
            relative = original.relative_to(self.root).as_posix()
            doc_id = PREFIX + relative
            try:
                path = self._path(doc_id)
                raw, text = self._read(path)
            except (OSError, ValueError, UnicodeError) as error:
                issues.append(dict(document_id=doc_id, reason=str(error)))
                continue
            malformed = []
            examples = list(literal_examples(text, malformed))
            issues.extend(dict(document_id=doc_id, **issue) for issue in malformed)
            for example in examples:
                basis = (example["function_name"] + " " + relative + " " + example["body"]).casefold()
                if not tokens or not all(token in basis for token in tokens):
                    continue
                exact = query.strip().upper() == example["function_name"]
                sha = hashlib.sha256(raw).hexdigest()
                hits.append(dict(document_id=doc_id, title=example["function_name"] + " — " + path.name,
                    relative_path=doc_id, source_path=str(path), source_sha256=sha, version=self.version,
                    source_kind="INSTALLED_TUTORIAL_TCL", function_name=example["function_name"],
                    score=1000 if exact else 10, line_range=[example["line"], example["line"]],
                    snippet=example["body"].strip()[:300],
                    read_arguments={"params": dict(document_id=doc_id, expected_sha256=sha,
                        start_line=example["line"], max_lines=80)},
                    source_is_not_execution_proof=True))
        # A file can demonstrate the same function several times. Keep the first
        # location, while the SHA still pins the complete original source file.
        unique = {}
        for hit in sorted(hits, key=lambda h: (-h["score"], h["document_id"], h["line_range"][0])):
            unique.setdefault((hit["document_id"], hit["function_name"]), hit)
        return dict(query="tutorial:" + query, limit=limit, version=self.version,
            total_matches=len(unique), matched_aliases=[], results=list(unique.values())[:limit],
            source_kind="INSTALLED_TUTORIAL_TCL", vendor_source_distributed=False,
            incomplete_sources=len(issues), source_issues=issues[:20], issues_truncated=len(issues) > 20)

    def read(self, document_id, start_line=1, max_lines=80, expected_sha256=None):
        if type(start_line) is not int or start_line < 1 or type(max_lines) is not int or max_lines < 1:
            raise ValueError("Use a positive tutorial line and line count")
        path = self._path(document_id)
        raw, text = self._read(path)
        sha = hashlib.sha256(raw).hexdigest()
        if expected_sha256 is not None and expected_sha256 != sha:
            raise ValueError("Installed tutorial bytes changed; rediscover the source")
        all_lines = text.splitlines()
        selected = all_lines[start_line - 1:start_line - 1 + min(max_lines, 200)]
        return dict(document_id=document_id, title=path.name, relative_path=document_id,
            source_path=str(path), source_sha256=sha, version=self.version,
            source_kind="INSTALLED_TUTORIAL_TCL", start_line=start_line,
            end_line=start_line + len(selected) - 1, line_range=[start_line, start_line + len(selected) - 1],
            total_lines=len(all_lines), content="\n".join(selected),
            lines=[dict(line=start_line + i, text=line) for i, line in enumerate(selected)])
