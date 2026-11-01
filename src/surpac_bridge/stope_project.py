"""Standard-library validation and reference inventory for native Stope Optimization activities."""
from __future__ import annotations

import hashlib
from pathlib import Path
import re
import xml.etree.ElementTree as ET

XML_SIZE_LIMIT = 2 * 1024 * 1024  # 2 MiB bound

PATH_ATTR_NAMES = {
    "file_name",
    "database_name",
    "filename",
    "file",
    "directory",
    "path",
}

KNOWN_OUTPUT_TAGS = {
    "output",
    "logger",
    "log_file",
    "log",
    "report",
    "stope_report",
    "detailed_report",
    "write",
    "writer",
    "evaluation_report",
}


def _local_tag(tag: str) -> str:
    """Strip XML namespace prefix if present."""
    if tag.startswith("{") and "}" in tag:
        return tag.split("}", 1)[1]
    return tag


def _sha256_file(path: Path) -> str:
    """Compute SHA-256 hex digest of a local regular file in chunks."""
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def _validate_path_string(val: str, owned_root: Path) -> str:
    """Validate that path is a nonempty literal local ASCII relative path inside owned_root."""
    if not isinstance(val, str) or not val:
        raise ValueError("Path attribute must be a non-empty string")
    if val != val.strip():
        raise ValueError(f"Path attribute must not have leading or trailing whitespace: '{val}'")
    if len(val) > 512:
        raise ValueError(f"Path attribute exceeds maximum length of 512 characters: '{val}'")
    if any(c in val for c in '\x00:<>"|'):
        raise ValueError("Path attribute contains an unsupported Windows filename character")
    try:
        val.encode("ascii")
    except UnicodeEncodeError:
        raise ValueError(f"Path attribute must be literal ASCII: '{val}'")
    if any(ord(c) < 32 or ord(c) == 127 for c in val):
        raise ValueError(f"Path attribute contains control characters: '{val}'")

    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", val) or val.lower().startswith(("http:", "https:", "ftp:", "file:")):
        raise ValueError(f"URL paths are forbidden: '{val}'")
    if val.startswith(("\\\\", "//")):
        raise ValueError(f"UNC paths are forbidden: '{val}'")
    if re.match(r"^[a-zA-Z]:", val):
        raise ValueError(f"Drive letter paths are forbidden: '{val}'")
    if val.startswith(("/", "\\")):
        raise ValueError(f"Leading slash / absolute paths are forbidden: '{val}'")
    if "\\" in val:
        raise ValueError(f"Backslashes are forbidden; use forward slashes: '{val}'")
    if any(c in val for c in "*?[]"):
        raise ValueError(f"Glob characters are forbidden in path: '{val}'")
    if "$" in val or "%" in val:
        raise ValueError(f"Environment variable substitutions are forbidden in path: '{val}'")

    parts = val.split("/")
    for part in parts:
        if not part:
            raise ValueError(f"Empty path segment in: '{val}'")
        if part in {".", ".."}:
            raise ValueError(f"Path traversal segment '{part}' is forbidden: '{val}'")
        if part.endswith((".", " ")):
            raise ValueError(f"Path segment ends with dot or space: '{part}'")
        if re.match(r"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\..*)?$", part, re.IGNORECASE):
            raise ValueError(f"Windows reserved device name forbidden: '{part}'")

    target = owned_root / val
    resolved = target.resolve()
    try:
        resolved.relative_to(owned_root)
    except ValueError:
        raise ValueError(f"Path '{val}' resolves outside owned working directory: '{resolved}'")

    curr = target.parent
    while curr != owned_root and curr.exists():
        try:
            curr.resolve().relative_to(owned_root)
        except ValueError:
            raise ValueError(f"Parent directory '{curr}' resolves outside owned working directory: '{curr.resolve()}'")
        curr = curr.parent

    return val


def validate_stope_project(
    path: str | Path,
    owned_cwd: str | Path,
    expected_dtd: str | Path | None,
    *,
    require_inputs: bool = True,
    require_fresh_outputs: bool = True,
) -> dict:
    """Validate a native Stope Optimization activity XML project and inventory references.

    Enforces XML size <= 2 MiB, Activity root only, rejection of ENTITY declarations,
    internal DTD subsets, and PUBLIC/untrusted DTDs. If a DOCTYPE is present, it must be
    a SYSTEM Activity declaration resolving to expected_dtd. Traverses file-bearing
    elements, checks path literal boundaries within owned_cwd, confirms geovia_blockmodel
    input (.mdl), binds input SHA-256 hashes, and guards against collisions or stale outputs.
    """
    xml_path = Path(path).resolve()
    if not xml_path.is_file():
        raise FileNotFoundError(f"Stope project file not found: {xml_path}")

    owned_root = Path(owned_cwd).resolve()
    if not owned_root.is_dir():
        raise NotADirectoryError(f"Owned working directory not found: {owned_cwd}")

    size = xml_path.stat().st_size
    if size > XML_SIZE_LIMIT:
        raise ValueError(f"Stope project XML file size ({size} bytes) exceeds 2 MiB bound")

    raw_bytes = xml_path.read_bytes()
    if len(raw_bytes) > XML_SIZE_LIMIT:
        raise ValueError(f"Stope project XML content ({len(raw_bytes)} bytes) exceeds 2 MiB bound")

    manifest_sha = hashlib.sha256(raw_bytes).hexdigest()

    # Check for entity declarations in normalized raw bytes
    normalized_bytes = raw_bytes.replace(b"\x00", b"").upper()
    if b"<!ENTITY" in normalized_bytes:
        raise ValueError("ENTITY declarations are forbidden")

    # Decode to text
    encodings = (("utf-32",) if raw_bytes.startswith((b'\xff\xfe\0\0', b'\0\0\xfe\xff')) else
                 ("utf-16",) if raw_bytes.startswith((b'\xff\xfe', b'\xfe\xff')) else
                 ("utf-8-sig", "gb18030"))
    for enc in encodings:
        try:
            text = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError('Unsupported or malformed project text encoding')

    if "<!entity" in text.lower():
        raise ValueError("ENTITY declarations are forbidden")

    # Check DOCTYPE declarations
    doctype_matches = list(re.finditer(r"<!DOCTYPE\b[\s\S]*?>", text, re.IGNORECASE))
    if len(doctype_matches) > 1:
        raise ValueError("Multiple DOCTYPE declarations found")

    in_memory_text = text
    if doctype_matches:
        dt_match = doctype_matches[0]
        dt_decl = dt_match.group(0)

        if "[" in dt_decl or "]" in dt_decl:
            raise ValueError("Internal DTD subsets are forbidden")
        if "public" in dt_decl.lower():
            raise ValueError("PUBLIC DTD declarations are forbidden")

        m = re.match(
            r"<!DOCTYPE\s+([A-Za-z0-9_:-]+)\s+SYSTEM\s+(?:\"([^\"]*)\"|'([^']*)')\s*>",
            dt_decl.strip(),
            re.IGNORECASE,
        )
        if not m:
            raise ValueError(f"Malformed or untrusted DOCTYPE declaration: {dt_decl}")

        root_name = m.group(1)
        sys_path = m.group(2) or m.group(3)
        if root_name != "Activity":
            raise ValueError(f"DOCTYPE root must be 'Activity', got '{root_name}'")
        if not sys_path:
            raise ValueError("DOCTYPE missing SYSTEM path")

        if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", sys_path) or sys_path.lower().startswith(
            ("http:", "https:", "ftp:", "file:")
        ):
            raise ValueError(f"Remote URL in DOCTYPE is forbidden: {sys_path}")

        if expected_dtd is None:
            raise ValueError("DOCTYPE is present but expected_dtd was not provided")

        expected_dtd_path = Path(expected_dtd).resolve()
        if not expected_dtd_path.is_file():
            raise ValueError(f"Expected DTD is not an existing file: {expected_dtd}")

        candidate = Path(sys_path)
        if not candidate.is_absolute():
            candidate = xml_path.parent / candidate
        candidate = candidate.resolve()

        if candidate != expected_dtd_path:
            raise ValueError(
                f"DOCTYPE SYSTEM DTD '{candidate}' does not match expected DTD '{expected_dtd_path}'"
            )

        # Strip approved DOCTYPE in memory only
        in_memory_text = (
            text[: dt_match.start()]
            + (" " * (dt_match.end() - dt_match.start()))
            + text[dt_match.end() :]
        )

    try:
        root = ET.fromstring(in_memory_text)
    except ET.ParseError as e:
        raise ValueError(f"Malformed XML in stope project: {e}") from e

    if _local_tag(root.tag) != "Activity":
        raise ValueError(f"Root element must be 'Activity', got '{root.tag}'")

    references = []
    has_geovia_blockmodel_input = False

    def walk(elem: ET.Element, ancestors: list[ET.Element]):
        nonlocal has_geovia_blockmodel_input
        if len(ancestors) > 64:
            raise ValueError('Stope project XML nesting exceeds64 levels')
        elem_tag = _local_tag(elem.tag).lower()

        for attr_name, attr_val in elem.attrib.items():
            attr_lower = attr_name.lower()
            is_path = False
            if attr_lower in PATH_ATTR_NAMES:
                is_path = True
            elif elem_tag == "log_file" and attr_lower == "name":
                is_path = True

            if not is_path:
                continue

            clean_path = _validate_path_string(attr_val, owned_root)

            ancestor_tags = [_local_tag(a.tag).lower() for a in ancestors]
            has_input = any(t == "input" for t in ancestor_tags)
            has_output = any(t in {"output", "logger"} for t in ancestor_tags)

            if has_input and has_output:
                raise ValueError(f"Conflicting Input and Output ancestor context for <{elem.tag}>")

            if has_input:
                role = "input"
            elif (
                has_output
                or elem_tag in KNOWN_OUTPUT_TAGS
                or any(t in KNOWN_OUTPUT_TAGS for t in ancestor_tags)
            ):
                role = "output"
            else:
                raise ValueError(
                    f"Unknown file-bearing context for element '<{elem.tag}>' attribute '{attr_name}'"
                )

            if elem_tag == "geovia_blockmodel" and role == "input":
                if clean_path.lower().endswith(".mdl"):
                    has_geovia_blockmodel_input = True
                else:
                    raise ValueError(
                        f"geovia_blockmodel must reference a local .mdl file, got: '{clean_path}'"
                    )

            references.append({
                "path": clean_path,
                "role": role,
                "sha256": None,
            })

        new_ancestors = ancestors + [elem]
        for child in elem:
            walk(child, new_ancestors)

    walk(root, [])

    if not has_geovia_blockmodel_input:
        raise ValueError("Project must contain at least one geovia_blockmodel input referencing a local .mdl file")

    seen_outputs = set()
    input_paths = {r["path"].casefold() for r in references if r["role"] == "input"}

    for ref in references:
        p = ref["path"].casefold()
        if ref["role"] == "output":
            if p in seen_outputs:
                raise ValueError(f"Duplicate output path declared: '{p}'")
            seen_outputs.add(p)
            if p in input_paths:
                raise ValueError(f"Collision: path is declared as both input and output: '{p}'")
            if p.lower().endswith(".dtm"):
                paired_str = Path(p).with_suffix(".str").as_posix()
                if paired_str in input_paths:
                    raise ValueError(
                        f"Collision: paired STR '{paired_str}' of output DTM '{p}' is declared as input"
                    )

    paired_outputs = {
        Path(r["path"]).with_suffix(".str").as_posix().casefold()
        for r in references if r["role"] == "output" and r["path"].lower().endswith(".dtm")
    }
    if paired_outputs.intersection(seen_outputs):
        raise ValueError("An explicit output collides with the paired STR of an output DTM")

    for ref in references:
        full_path = owned_root / ref["path"]
        if ref["role"] == "input":
            if require_inputs:
                if not full_path.is_file():
                    raise FileNotFoundError(f"Referenced input file not found: '{ref['path']}'")
                if full_path.is_dir():
                    raise ValueError(f"Referenced input must be a regular file: '{ref['path']}'")
                ref["sha256"] = _sha256_file(full_path)
            else:
                if full_path.is_file():
                    ref["sha256"] = _sha256_file(full_path)
                else:
                    ref["sha256"] = None
        elif ref["role"] == "output":
            ref["sha256"] = None
            if require_fresh_outputs:
                if full_path.exists():
                    raise FileExistsError(f"Output file already exists and is not fresh: '{ref['path']}'")
                if ref["path"].lower().endswith(".dtm"):
                    paired_str = full_path.with_suffix(".str")
                    if paired_str.exists():
                        rel_str = Path(ref["path"]).with_suffix(".str").as_posix()
                        raise FileExistsError(
                            f"Paired STR for output DTM already exists and is not fresh: '{rel_str}'"
                        )

    cleaned_refs = [
        {"path": r["path"], "role": r["role"], "sha256": r["sha256"]}
        for r in references
    ]

    return {
        "manifest_sha256": manifest_sha,
        "manifest_xml_sha": manifest_sha,
        "references": cleaned_refs,
        "files": cleaned_refs,
        "paths": [r["path"] for r in cleaned_refs],
        "roles": {r["path"]: r["role"] for r in cleaned_refs},
        "sha256": {r["path"]: r["sha256"] for r in cleaned_refs},
    }
