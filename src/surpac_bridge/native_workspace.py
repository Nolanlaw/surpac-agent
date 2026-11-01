"""Explicit input copies for one owned native session, including local Access DDBs."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import shutil
import xml.etree.ElementTree as ET

from .gui_control import write_json

# Native 2020 imports: AutoCAD/MicroStation, OBJ triangulations, and raw
# point clouds. Compound files are explicit manifest entries, not recursive
# source-directory copies. Their relative layout and original bytes are kept.
DATA_SUFFIXES = {
    ".csv", ".txt", ".str", ".stl", ".dtm", ".dxf", ".dwg", ".dgn", ".obj",
    ".las", ".laz", ".asc", ".xyz", ".xyzrgb",
    ".mdl", ".con", ".dsc", ".mdb", ".accdb", ".ddb", ".not", ".evg", ".vgm", ".sdm", ".bls",
    ".dspc", ".cgrpc", ".dat", ".mtl", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp",
    ".ssi",  # Selected ring/project data; staging does not apply application settings.
    ".sdb", ".sna",  # Survey connection definitions and saved network observations.
    ".swa", ".lpf", ".dwf",  # Native workspace, saved log format and plotted work copies.
    ".dsmp", ".dsep",  # Dynamic Shells model and estimation parameters.
    ".mod", ".par", ".res", ".msq", ".pil",  # Whittle exchange data, never executed.
    ".xml",  # Only bounded native SSO Activity projects are admitted below.
}
DATABASE_DEFINITION_SUFFIXES = {".ddb", ".sdb"}
PARAMETER_ROOTS = {".dsmp": "RapidResourceModellingData", ".dsep": "EstimationParametersData"}


def validate_parameter_file(source):
    """Admit the two native XML data formats; never evaluate external entities."""
    limit = 2 * 1024**2
    if source.stat().st_size > limit:
        raise ValueError("Dynamic Shells parameter file exceeds 2 MiB")
    with source.open('rb') as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("Dynamic Shells parameter file exceeds 2 MiB")
    # Native saves UTF-16. Removing NULs also catches declarations in UTF-16/32
    # before ElementTree can expand an entity; bytes are never rewritten.
    declarations = raw.replace(b'\x00', b'').upper()
    if b'<!DOCTYPE' in declarations or b'<!ENTITY' in declarations:
        raise ValueError("DTD and ENTITY declarations are not parameter data")
    try:
        node = ET.fromstring(raw)
    except (ET.ParseError, ValueError) as error:
        raise ValueError("Malformed Dynamic Shells parameter XML") from error
    if node.tag != PARAMETER_ROOTS[source.suffix.lower()]:
        raise ValueError("Dynamic Shells parameter XML root does not match the file type")


def data_name(value):
    """A bounded relative manifest path, never a device, traversal or script."""
    if not isinstance(value, str) or len(value) > 512 or "\\" in value:
        raise ValueError("Use an ASCII relative data path with forward slashes")
    parts = value.split("/")
    if (not 1 <= len(parts) <= 8 or any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,119}", p)
            or p.endswith((".", " ")) or Path(p).is_reserved() for p in parts)
            or Path(value).suffix.lower() not in DATA_SUFFIXES):
        raise ValueError("Use ordinary relative data names; scripts/configuration, devices and path escapes are excluded")
    return value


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


def local_ddb(raw, encoding):
    """Read the two shipped local Access formats, without evaluating a schema."""
    if encoding not in {"utf-8", "gb18030"}:
        raise ValueError("Supply the source DDB encoding explicitly: utf-8 or gb18030")
    text = raw.decode(encoding)
    if text.encode(encoding) != raw:
        raise ValueError("DDB source does not roundtrip in the supplied encoding")
    types = re.findall(r'^\s*TYPE\s+"([^"]+)"\s*$', text, re.M)
    # Exactly one database TYPE is quoted; table field TYPEs are unquoted.
    if len(types) != 1 or types[0] not in {"access2000", "access"}:
        raise ValueError("Only an explicitly copied local Access DDB/database pair is supported")
    names = re.findall(r'^DATABASE[ \t]+(?:"([^"\r\n]+)"|([A-Za-z][A-Za-z0-9_.-]*))[ \t]*\r?$', text, re.M)
    if len(names) != 1 or len(re.findall(r'^\s*DATABASE\b', text, re.M)) != 1:
        raise ValueError("Expected exactly one literal DATABASE header")
    specs = re.findall(r'^\s*DB_SPECIFIC\s+"([^"\r\n]+)"\s*$', text, re.M)
    if len(specs) != len(re.findall(r'^\s*DB_SPECIFIC\b', text, re.M)):
        raise ValueError("Malformed database-specific metadata is not a literal local connection")
    if any(s.split("=", 1)[0] not in {"directory", "include_tables", "include_fields"} or "=" not in s for s in specs):
        raise ValueError("Only local directory and table/field inclusion metadata are admitted; external connection keys are excluded")
    directories = [s.split("=", 1)[1] for s in specs if s.startswith("directory=")]
    if len(directories) > 1:
        raise ValueError("Expected at most one local directory connection header")
    return text, types[0], names[0][0] or names[0][1], directories


def relocate_ddb(raw, name, directory, encoding):
    """Relocate copied connection headers, preserving all table schema lines."""
    text, database_type, _, directories = local_ddb(raw, encoding)
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", name):
        raise ValueError("Use a simple ASCII copied database name")
    location = directory.as_posix()
    if any(c in location for c in '"\r\n'):
        raise ValueError("Unsupported copied database directory")
    text, count = re.subn(r'^DATABASE[ \t]+(?:"[^"\r\n]+"|[A-Za-z][A-Za-z0-9_.-]*)[ \t]*(?=\r?$)', 'DATABASE "' + name + '"', text, flags=re.M)
    if count != 1:
        raise ValueError("Expected exactly one literal DATABASE header")
    if directories:
        text, count = re.subn(r'^([ \t]*DB_SPECIFIC[ \t]+)"directory=[^"\r\n]*"(?=\r?$)',
                             lambda m: m[1] + '"directory=' + location + '"', text, flags=re.M)
        if count != 1:
            raise ValueError("Expected exactly one local directory connection header")
    else:
        # Native 2020 Access/ACCDB schemas may omit directory and use the
        # current working directory. Make the copied connection explicit.
        newline = "\r\n" if "\r\n" in text else "\n"
        text, count = re.subn(r'^([ \t]*TYPE[ \t]+"' + database_type + r'"[ \t]*)(?=\r?$)',
                             lambda m: m[1] + newline + '  DB_SPECIFIC "directory=' + location + '"',
                             text, flags=re.M)
        if count != 1:
            raise ValueError("Cannot locate the unique database type header")
    return text.encode(encoding)


def _manifest(root, session_id):
    return root / "runs/native-workspace" / session_id / "inputs.json"


def copy_inputs(root, manager, cwd, command_id, files, *, ddb_encoding=None,
                dxf_coordinate_unit=None, dxf_unit_evidence=None, stope_dtd=None):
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
        data_name(name)
        if name.casefold() in names:
            raise ValueError("Use unique ASCII data filenames; scripts, configuration and executable files are excluded")
        if source.suffix.lower() not in DATA_SUFFIXES or source.suffix.lower() != Path(name).suffix.lower():
            raise ValueError("Copied data keeps its original file type; scripts/configuration cannot be renamed into inputs")
        if not re.fullmatch(r"[0-9a-f]{64}", item["source_sha256"]) or fingerprint(source) != item["source_sha256"]:
            raise ValueError("Selected source hash changed; inspect it before creating a new copy")
        if source.suffix.lower() in PARAMETER_ROOTS:
            validate_parameter_file(source)
        if source.suffix.lower() == '.xml':
            from .stope_project import validate_stope_project
            validate_stope_project(source, cwd, stope_dtd,
                                   require_inputs=False, require_fresh_outputs=False)
        total += source.stat().st_size
        if total > 2 * 1024**3:
            raise ValueError("Selected inputs exceed 2 GiB; split by meaningful project units")
        names.add(name.casefold())
        selected.append((source, name, item["source_sha256"]))
    unit_updates = {}
    if (dxf_coordinate_unit is None) != (dxf_unit_evidence is None):
        raise ValueError("A DXF unit declaration requires both dxf_coordinate_unit and explicit dxf_unit_evidence")
    if dxf_coordinate_unit is not None:
        if not isinstance(dxf_unit_evidence, str) or not 1 <= len(dxf_unit_evidence.strip()) <= 1024:
            raise ValueError("State the source of the actual coordinate unit; do not infer it from a DXF default")
        from .dxf_units import declare_dxf_units
        for source, name, sha in selected:
            if source.suffix.lower() != '.dxf':
                continue
            if source.stat().st_size > 32 * 1024**2:
                raise ValueError("DXF metadata declaration is limited to32MiB ASCII files")
            raw = source.read_bytes()
            if hashlib.sha256(raw).hexdigest() != sha:
                raise ValueError("Selected DXF source changed before metadata declaration")
            data, proof = declare_dxf_units(raw, dxf_coordinate_unit)
            # The file helper retains the exact changed byte span for proof;
            # public MCP receipts encode those bounded byte values as hex.
            proof = {key + '_hex' if isinstance(value, (bytes, bytearray)) else key:
                     bytes(value).hex() if isinstance(value, (bytes, bytearray)) else value
                     for key, value in proof.items()}
            unit_updates[name] = (data, dict(coordinate_unit=dxf_coordinate_unit,
                unit_evidence=dxf_unit_evidence, scaled_coordinates=False, proof=proof))
        if not unit_updates:
            raise ValueError("A DXF unit declaration requires an explicitly selected DXF file")
    by_name = {name.casefold(): (source, name, sha) for source, name, sha in selected}
    for source, name, sha in selected:
        if source.suffix.lower() == ".dtm":
            if Path(name).name.casefold() != source.name.casefold():
                raise ValueError("Keep the native DTM filename; renaming copied bytes can break its internal STR reference")
            if Path(name).with_suffix(".str").as_posix().casefold() not in by_name:
                raise ValueError("A native DTM requires its explicitly selected same-named STR companion")
    ddbs = [item for item in selected if Path(item[1]).suffix.lower() in DATABASE_DEFINITION_SUFFIXES]
    companions = {}
    for source, name, sha in ddbs:
        _, kind, _, _ = local_ddb(source.read_bytes(), ddb_encoding)
        matches = [by_name[candidate] for suffix in (".mdb", ".accdb")
                   if (candidate := Path(name).with_suffix(suffix).as_posix().casefold()) in by_name]
        if len(matches) != 1 or (kind == "access2000" and Path(matches[0][1]).suffix.lower() != ".mdb"):
            raise ValueError("A local DDB requires one same-named same-directory database: MDB for access2000, MDB/ACCDB for access")
        companions[name] = (matches[0][1], kind)
    destination = cwd / ("inputs-" + command_id)
    if not destination.resolve().is_relative_to(cwd):
        raise ValueError("Input destination escapes owned directory")
    intent = dict(action="stage_native_inputs", files=files, ddb_encoding=ddb_encoding)
    if dxf_coordinate_unit is not None:
        intent.update(dxf_coordinate_unit=dxf_coordinate_unit, dxf_unit_evidence=dxf_unit_evidence)

    def work(receipts):
        destination.mkdir(exist_ok=False)
        copied, databases = [], []
        for source, name, original_sha in selected:
            target = destination / name
            if not target.resolve().is_relative_to(destination.resolve()):
                raise ValueError("Input target is redirected outside its batch")
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.parent.resolve().is_relative_to(destination.resolve()):
                raise ValueError("Input directory is redirected outside its batch")
            if target.suffix.lower() in DATABASE_DEFINITION_SUFFIXES:
                data = relocate_ddb(source.read_bytes(), target.stem, target.parent, ddb_encoding)
                with target.open("xb") as stream:
                    stream.write(data)
                companion, kind = companions[name]
                entry = dict(ddb=str(target), database_path=str(destination / companion),
                             database_type=kind, encoding=ddb_encoding)
                if Path(companion).suffix.lower() == ".mdb":
                    entry["mdb"] = entry["database_path"]  # Existing receipts remain compatible.
                databases.append(entry)
            elif name in unit_updates:
                with target.open("xb") as stream:
                    stream.write(unit_updates[name][0])
            else:
                with source.open("rb") as src, target.open("xb") as dst:
                    shutil.copyfileobj(src, dst)
            actual_sha = fingerprint(target)
            if fingerprint(source) != original_sha or (target.suffix.lower() not in DATABASE_DEFINITION_SUFFIXES and name not in unit_updates and actual_sha != original_sha):
                raise ValueError("Source changed while copying; preserve partial outputs and reconcile")
            copied.append(dict(source=str(source), source_sha256=original_sha,
                artifact=target.relative_to(root).as_posix(), native_path=target.as_posix(),
                sha256=actual_sha, size_bytes=target.stat().st_size,
                copied_schema_relocated=target.suffix.lower() in DATABASE_DEFINITION_SUFFIXES))
            if name in unit_updates:
                copied[-1]["dxf_unit_declaration"] = unit_updates[name][1]
        manifest_path = _manifest(root, manager.session_id)
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        if not manifest_path.parent.resolve().is_relative_to(root):
            raise ValueError("Native workspace manifest is redirected outside the project")
        prior = json.loads(manifest_path.read_text(encoding="utf8")) if manifest_path.exists() else dict(database_copies=[], batches=[])
        prior["database_copies"].extend(databases)
        prior["batches"].append(dict(command_id=command_id, files=copied))
        write_json(manifest_path, prior)
        return dict(files=copied, database_copies=databases, originals_preserved=True,
                    connection_headers_relocated_only=bool(databases) and not unit_updates,
                    dxf_unit_metadata_declared=bool(unit_updates), native_execution_verified=False)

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
        raise ValueError("First stage a copied local DDB/database pair with surpac_session_stage_inputs")
    manifest = json.loads(path.read_text(encoding="utf8"))
    found = []
    for item in manifest.get("database_copies", []):
        ddb = Path(item["ddb"]).resolve(strict=True)
        database = Path(item.get("database_path") or item["mdb"]).resolve(strict=True)
        if (not ddb.is_relative_to(cwd) or not database.is_relative_to(cwd) or ddb.parent != database.parent
                or ddb.suffix.lower() not in DATABASE_DEFINITION_SUFFIXES or database.suffix.lower() not in {".mdb", ".accdb"}
                or ddb.stem.casefold() != database.stem.casefold()):
            raise ValueError("Copied database paths escaped the owned work-copy directory")
        _, kind, name, directories = local_ddb(ddb.read_bytes(), item["encoding"])
        has_dir = len(directories) == 1 and Path(directories[0]).resolve() == ddb.parent
        no_dir = len(directories) == 0 and item.get("created") is True and ddb.parent == cwd
        if ((not has_dir and not no_dir)
                or name.casefold() != ddb.stem.casefold()
                or (kind == "access2000" and database.suffix.lower() != ".mdb")
                or (item.get("database_type") and item["database_type"] != kind)):
            raise ValueError("Copied database connection changed; reconcile instead of using an external source")
        entry = dict(ddb=str(ddb), database_path=str(database), database_type=kind)
        if database.suffix.lower() == ".mdb":
            entry["mdb"] = str(database)
        if item.get("created"):
            entry["created"] = True
        found.append(entry)
    if not found:
        raise ValueError("No copied local database context exists in this session")
    return found


def verify_and_register_created_database(root, session_id, cwd, stem, expected_dbtyp, encoding=None, *, definition_suffix=".ddb"):
    """Verify a freshly created local Access database and register it in the session manifest."""
    root, cwd = Path(root).resolve(), Path(cwd).resolve()
    if definition_suffix not in DATABASE_DEFINITION_SUFFIXES:
        raise ValueError("Only native DDB and SDB connection definitions are supported")
    ddb_path = cwd / f"{stem}{definition_suffix}"
    if not ddb_path.is_file():
        raise ValueError(f"Created database definition '{stem}{definition_suffix}' is absent or not a regular file")
    if ddb_path.is_symlink() or (hasattr(ddb_path, "is_junction") and ddb_path.is_junction()):
        raise ValueError("Created DDB file cannot be a symlink or junction")
    if not ddb_path.resolve().is_relative_to(cwd):
        raise ValueError("Created DDB path escaped working directory")

    mdb_path = cwd / f"{stem}.mdb"
    accdb_path = cwd / f"{stem}.accdb"
    if mdb_path.exists() and accdb_path.exists():
        raise ValueError("Ambiguous database output: both .mdb and .accdb exist")
    if not mdb_path.is_file() and not accdb_path.is_file():
        raise ValueError(f"Created companion database output ({stem}.accdb or {stem}.mdb) is absent or not a regular file")

    companion = accdb_path if accdb_path.is_file() else mdb_path
    if companion.is_symlink() or (hasattr(companion, "is_junction") and companion.is_junction()):
        raise ValueError("Created companion database cannot be a symlink or junction")
    if not companion.resolve().is_relative_to(cwd):
        raise ValueError("Created companion database escaped working directory")

    raw = ddb_path.read_bytes()
    detected_encoding = None
    parsed = None
    last_err = None
    encodings = [encoding] if encoding else ["utf-8", "gb18030"]
    for enc in encodings:
        try:
            parsed = local_ddb(raw, enc)
            detected_encoding = enc
            break
        except (UnicodeDecodeError, ValueError) as err:
            last_err = err
            continue

    if parsed is None:
        if last_err:
            raise last_err
        raise ValueError("Failed to parse created DDB as a local Access database")

    _, kind, name, directories = parsed
    if name.casefold() != stem.casefold():
        raise ValueError(f"Created DDB database name '{name}' does not match target stem '{stem}'")

    if directories:
        if len(directories) > 1 or Path(directories[0]).resolve() != cwd:
            raise ValueError("Created DDB directory header points outside working directory")

    if expected_dbtyp:
        norm_expected = expected_dbtyp.lower()
        if norm_expected == "access2000":
            if kind != "access2000":
                raise ValueError(f"Created database type '{kind}' does not match expected '{expected_dbtyp}'")
            if companion.suffix.lower() != ".mdb":
                raise ValueError("access2000 requires .mdb companion database")
        elif norm_expected == "access":
            if kind != "access":
                raise ValueError(f"Created database type '{kind}' does not match expected '{expected_dbtyp}'")
        else:
            raise ValueError(f"Unsupported expected database type: {expected_dbtyp}")

    manifest_path = _manifest(root, session_id)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    if not manifest_path.parent.resolve().is_relative_to(root):
        raise ValueError("Native workspace manifest is redirected outside the project")

    prior = json.loads(manifest_path.read_text(encoding="utf8")) if manifest_path.exists() else dict(database_copies=[], batches=[])
    for item in prior.get("database_copies", []):
        if Path(item["ddb"]).resolve() == ddb_path.resolve():
            return item

    entry = dict(
        ddb=str(ddb_path.resolve()),
        database_path=str(companion.resolve()),
        database_type=kind,
        encoding=detected_encoding,
        created=True,
    )
    if companion.suffix.lower() == ".mdb":
        entry["mdb"] = entry["database_path"]

    prior.setdefault("database_copies", []).append(entry)
    write_json(manifest_path, prior)
    return entry
