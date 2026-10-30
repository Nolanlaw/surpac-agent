"""Explicit input copies for one owned native session, including local Access DDBs."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import shutil

from .gui_control import write_json

DATA_SUFFIXES = {".csv", ".txt", ".str", ".stl", ".dtm", ".dxf", ".dwg", ".mdl", ".con", ".dsc", ".mdb", ".ddb", ".not"}


def fingerprint(path):
    before = path.stat()
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(chunk)
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ValueError("Selected source changed during fingerprinting")
    return value.hexdigest()


def relocate_ddb(raw, name, directory, encoding):
    """Change only two literal connection headers, preserving all schema lines."""
    if encoding not in {"utf-8", "gb18030"}:
        raise ValueError("Supply the source DDB encoding explicitly: utf-8 or gb18030")
    text = raw.decode(encoding)
    if text.encode(encoding) != raw:
        raise ValueError("DDB source does not roundtrip in the supplied encoding")
    types = re.findall(r'^\s*TYPE\s+"([^"]+)"\s*$', text, re.M)
    # Exactly one database TYPE is quoted; table field TYPEs are unquoted.
    if types != ["access2000"]:
        raise ValueError("Only a local access2000 DDB/MDB pair can be relocated; ODBC/server connections are excluded")
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", name):
        raise ValueError("Use a simple ASCII copied database name")
    location = directory.as_posix()
    if any(c in location for c in '"\r\n'):
        raise ValueError("Unsupported copied database directory")
    text, count = re.subn(r'^DATABASE\s+"[^"\r\n]+"(?=\r?$)', 'DATABASE "' + name + '"', text, flags=re.M)
    if count != 1:
        raise ValueError("Expected exactly one literal DATABASE header")
    text, count = re.subn(r'^(\s*DB_SPECIFIC\s+)"directory=[^"\r\n]*"(?=\r?$)',
                         lambda m: m[1] + '"directory=' + location + '"', text, flags=re.M)
    if count != 1:
        raise ValueError("Expected exactly one local directory connection header")
    return text.encode(encoding)


def _manifest(root, session_id):
    return root / "runs/native-workspace" / session_id / "inputs.json"


def copy_inputs(root, manager, cwd, command_id, files, *, ddb_encoding=None):
    root, cwd = Path(root).resolve(), Path(cwd).resolve()
    if not cwd.is_relative_to(root) or cwd == root:
        raise ValueError("Native inputs require the exact owned work-copy directory")
    if not isinstance(files, list) or not 1 <= len(files) <= 64:
        raise ValueError("Supply 1..64 explicitly selected source files")
    selected, names, total = [], set(), 0
    for item in files:
        if not isinstance(item, dict) or set(item) != {"source", "source_sha256", "name"}:
            raise ValueError("Each source needs source, source_sha256 and destination name")
        source, name = Path(item["source"]), item["name"]
        if not source.is_absolute() or not source.is_file():
            raise ValueError("Use an explicitly selected absolute source file")
        source = source.resolve(strict=True)
        if (not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,119}", name)
                or Path(name).suffix.lower() not in DATA_SUFFIXES or name.casefold() in names):
            raise ValueError("Use unique ASCII data filenames; scripts, configuration and executable files are excluded")
        if source.suffix.lower() not in DATA_SUFFIXES or source.suffix.lower() != Path(name).suffix.lower():
            raise ValueError("Copied data keeps its original file type; scripts/configuration cannot be renamed into inputs")
        if not re.fullmatch(r"[0-9a-f]{64}", item["source_sha256"]) or fingerprint(source) != item["source_sha256"]:
            raise ValueError("Selected source hash changed; inspect it before creating a new copy")
        total += source.stat().st_size
        if total > 2 * 1024**3:
            raise ValueError("Selected inputs exceed 2 GiB; split by meaningful project units")
        names.add(name.casefold())
        selected.append((source, name, item["source_sha256"]))
    by_name = {name.casefold(): (source, name, sha) for source, name, sha in selected}
    ddbs = [item for item in selected if Path(item[1]).suffix.lower() == ".ddb"]
    for source, name, sha in ddbs:
        if (Path(name).stem + ".mdb").casefold() not in by_name:
            raise ValueError("A copied DDB requires its same-named copied MDB in this request")
    destination = cwd / ("inputs-" + command_id)
    if not destination.resolve().is_relative_to(cwd):
        raise ValueError("Input destination escapes owned directory")
    intent = dict(action="stage_native_inputs", files=files, ddb_encoding=ddb_encoding)

    def work(receipts):
        destination.mkdir(exist_ok=False)
        copied, databases = [], []
        for source, name, original_sha in selected:
            target = destination / name
            if target.suffix.lower() == ".ddb":
                data = relocate_ddb(source.read_bytes(), target.stem, destination, ddb_encoding)
                with target.open("xb") as stream:
                    stream.write(data)
                databases.append(dict(ddb=str(target), mdb=str(target.with_suffix(".mdb")), encoding=ddb_encoding))
            else:
                with source.open("rb") as src, target.open("xb") as dst:
                    shutil.copyfileobj(src, dst)
            actual_sha = fingerprint(target)
            if fingerprint(source) != original_sha or (target.suffix.lower() != ".ddb" and actual_sha != original_sha):
                raise ValueError("Source changed while copying; preserve partial outputs and reconcile")
            copied.append(dict(source=str(source), source_sha256=original_sha,
                artifact=target.relative_to(root).as_posix(), native_path=str(target),
                sha256=actual_sha, size_bytes=target.stat().st_size,
                copied_schema_relocated=target.suffix.lower() == ".ddb"))
        manifest_path = _manifest(root, manager.session_id)
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        if not manifest_path.parent.resolve().is_relative_to(root):
            raise ValueError("Native workspace manifest is redirected outside the project")
        prior = json.loads(manifest_path.read_text(encoding="utf8")) if manifest_path.exists() else dict(database_copies=[], batches=[])
        prior["database_copies"].extend(databases)
        prior["batches"].append(dict(command_id=command_id, files=copied))
        write_json(manifest_path, prior)
        return dict(files=copied, database_copies=databases, originals_preserved=True,
                    connection_headers_relocated_only=bool(databases), native_execution_verified=False)

    result = manager._command(command_id, intent, work)
    if result.get("state") == "SUCCEEDED":
        for item in result.get("files", []):
            target = Path(item["native_path"]).resolve(strict=True)
            if not target.is_relative_to(destination) or fingerprint(target) != item["sha256"]:
                raise ValueError("Staged snapshot has since changed; reconcile the original receipt rather than copying again")
    return result


def verify_database_context(root, session_id, cwd):
    """Require copied local connections before database commands are submitted."""
    root, cwd = Path(root).resolve(), Path(cwd).resolve()
    path = _manifest(root, session_id)
    if not path.is_file():
        raise ValueError("First stage a copied local DDB/MDB with surpac_session_stage_inputs")
    manifest = json.loads(path.read_text(encoding="utf8"))
    found = []
    for item in manifest.get("database_copies", []):
        ddb, mdb = Path(item["ddb"]).resolve(strict=True), Path(item["mdb"]).resolve(strict=True)
        if not ddb.is_relative_to(cwd) or not mdb.is_relative_to(cwd) or ddb.parent != mdb.parent:
            raise ValueError("Copied database paths escaped the owned work-copy directory")
        text = ddb.read_bytes().decode(item["encoding"])
        directories = re.findall(r'^\s*DB_SPECIFIC\s+"directory=([^"\r\n]+)"\s*$', text, re.M)
        if len(directories) != 1 or Path(directories[0]).resolve() != ddb.parent:
            raise ValueError("Copied database connection changed; reconcile instead of using an external source")
        found.append(dict(ddb=str(ddb), mdb=str(mdb)))
    if not found:
        raise ValueError("No copied local database context exists in this session")
    return found
