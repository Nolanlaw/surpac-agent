"""Discover installed native functions and open them through a data-only SCL bridge.

The catalogue is default-field metadata, not a complete schema or execution proof.
Native forms block their request; Java controls remain on their separate channel.
"""
from __future__ import annotations

import hashlib
import json
import os
from functools import lru_cache
from pathlib import Path
import re
import threading

from .commit_boundary import (
    COMMITTED, DISPATCHING, NATIVE_RETURNED, NOT_SUBMITTED, OUTCOME_UNKNOWN,
    PREPARED, VERIFIED_PARTIAL, VERIFYING, atomic_write_json,
    process_generation_alive, read_process_start_time,
)
from .file_fingerprints import FileFingerprintCache
from .java_controls import owned_binding
from .runtime import surpac_executable
from .session import NativeSessionClient, SessionIdentity, _process_identity
from .native_parameters import literal_scalar as scalar, render_body
from .native_parameter_sources import load_parameter_specs, load_command_source, _load_help_source
from .native_form_definitions import parse_guido_form, MAX_SOURCE_LENGTH
from .native_form_definitions import iter_commands as _resource_commands
from .native_graphics_parameters import GraphicsParameters, describe_graphics_parameters

ENTRY = re.compile(r'^"_FUNCTION\.(.+?)\._FORM\.(frm\d+)\.\d+\._FIELD\.([^"\s]+)"', re.M)
NAME = re.compile(r"[A-Z0-9][A-Z0-9 _/().-]{0,119}")
FORM_ID = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,79}")
BLOCKED = re.compile(r"\b(?:MACRO|PLAYBACK|SHELL|EXECUTE|SYSTEM|DEFAULTS?|PROFILES?|LICEN[CS]E|CONFIG(?:URATION)?|INSTALL|DIRECTORY|ENVIRONMENT|ODBC|SQL)\b|^(?:EXIT|QUIT|EXIT SURPAC|SURPAC EXIT)$")
# In these installed commands a profile is a surveyed/design cross-section,
# not an application configuration profile. Keep the administrative exclusion
# for every other command, including longer names containing these words.
GEOMETRIC_PROFILE_FUNCTIONS = frozenset({
    "PROFILE SURVEY", "US PROFILE SURVEY", "STOPE PROFILE", "STOPE PROFILE CALC",
    "TRIANGULATE CENTRE LINE AND PROFILE",
    "CREATE ROAD PROFILE", "CREATE LONGITUDINAL PROFILE", "APPLY LONGITUDINAL PROFILE",
})
PROJECT_DATA_FUNCTIONS = frozenset({"SAVE RING DEFAULTS"})
DATABASE_FUNCTION = re.compile(r"\b(?:DATABASE|DB|DHL)\b")
TERMINAL = {"RETURNED_OK", "RETURNED_ERROR_OR_CANCELLED", "REJECTED_BEFORE_NATIVE", "FAILED"}
RUNTIME_FILES = {"binding.json", "owned_launch.json", "bootstrap.tcl", "bootstrap.tsv",
                 "defaults-display.ssi", "stdout.log", "stderr.log"}


def blocked_function(name):
    return name not in GEOMETRIC_PROFILE_FUNCTIONS | PROJECT_DATA_FUNCTIONS and bool(BLOCKED.search(name))


def identifier(value, length=80):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0," + str(length - 1) + "}", value):
        raise ValueError("Use an exact simple owned session/command ID")
    return value


def literal(value):
    return "[encoding convertfrom utf-8 [binary format H* {" + str(value).encode("utf8").hex() + "}]]"


def parse_catalogue(text):
    functions = {}
    for function, form, field in ENTRY.findall(text):
        if NAME.fullmatch(function):
            functions.setdefault(function, {}).setdefault(form, set()).add(field)
    return {fn: {form: sorted(fields) for form, fields in sorted(forms.items())}
            for fn, forms in sorted(functions.items())}


def metadata_text(raw):
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("gb18030")


@lru_cache(maxsize=512)
def _parsed_declaration(raw, form):
    return parse_guido_form(metadata_text(raw), expected_form_id=form)


def declared_forms(functions, forms_dir, help_links=None):
    """Read only installed, mapped form files; no Tcl execution or callbacks."""
    definitions, fingerprints, total = {}, [], 0
    paths = {form: forms_dir / (form[3:] + ".tcl")
             for forms in functions.values() for form in forms if re.fullmatch(r"frm\d+", form)}
    # Modern installed forms also have literal names such as MultiBenchDesign.
    # A unique exact filename match is a candidate association, never execution
    # proof. Do not fuzzy-match labels, evaluate callbacks, or replace legacy IDs.
    named = {}
    for path in forms_dir.glob("*.tcl"):
        if FORM_ID.fullmatch(path.stem) and not re.fullmatch(r"frm\d+", path.stem):
            named.setdefault(re.sub(r"[^A-Z0-9]", "", path.stem.upper()), []).append(path)
    associations = {key: list(names) for key, names in (help_links or {}).items()}
    for context in associations:
        filename = context[3:] if re.fullmatch(r'frm\d+', context) else context
        paths.setdefault(context, forms_dir / (filename + '.tcl'))
    for function, forms in functions.items():
        hits = named.get(re.sub(r"[^A-Z0-9]", "", function), [])
        if not forms and len(hits) == 1:
            path = hits[0]
            paths[path.stem] = path
            associations.setdefault(path.stem, []).append(function)
    for form, path in sorted(paths.items()):
        if not path.is_file():
            continue
        if not path.resolve().is_relative_to(forms_dir.resolve()) or path.stat().st_size > MAX_SOURCE_LENGTH:
            raise ValueError("Installed form declaration is redirected or unexpectedly large")
        raw = path.read_bytes()
        total += len(raw)
        if total > 64 * 1024 * 1024:
            raise ValueError("Installed form declarations exceed64MiB")
        sha = hashlib.sha256(raw).hexdigest()
        fingerprints.append((form, sha))
        try:
            definition = _parsed_declaration(raw, form)
        except (ValueError, UnicodeError) as exc:
            definition = dict(form_id=form, fields={}, tables={}, complete=False,
                              unsupported=[dict(type="unreadable_declaration", message=str(exc))])
        definition = dict(definition, source=dict(path=str(path), sha256=sha))
        # Admit only the literal inputs actually extracted by the inert parser.
        # Unrelated callbacks and unknown widgets are opaque; they no longer
        # suppress safe sibling inputs. Their contents never declare parameters.
        unusable = {"unreadable_declaration", "no_form_found", "syntax_error", "dynamic_form_id", "form_id_mismatch"}
        if any(item["type"] == "form_id_mismatch" for item in definition["unsupported"]):
            candidate = _parsed_declaration(raw, None)
            if (FORM_ID.fullmatch(candidate.get("form_id") or "")
                    and not any(item["type"] in unusable for item in candidate["unsupported"])):
                # The registry/file name is the SclFunction parameter context;
                # a reusable Guido class may have another name (even `form`).
                # Keep that exact context and its own file's fields. Never
                # create a global alias from the declared class name.
                definition = dict(candidate, source=definition["source"],
                    registry_form_id=form, declaration_form_id=candidate["form_id"],
                    association="EXACT_MAPPED_FILE_DISTINCT_GUIDO_CLASS",
                    unsupported=definition["unsupported"] + candidate["unsupported"], complete=False)
        blockers = unusable - ({"form_id_mismatch"} if definition.get("declaration_form_id") else set())
        usable = not any(item["type"] in blockers for item in definition["unsupported"])
        if usable:
            from .native_form_records import parse_legacy_record_fields
            try:
                definition["records"] = parse_legacy_record_fields(metadata_text(raw))
            except ValueError as error:
                # An opaque callback must not disable unrelated literal widgets.
                definition["records"] = {}
                definition["unsupported"] = [*definition["unsupported"],
                    dict(type="opaque_legacy_records", message=str(error))]
        definition["literal_parameters_available"] = usable
        definition["literal_parameter_scope"] = "LITERAL_DECLARATIONS_ONLY"
        if form in associations:
            definition["association"] = ("OFFICIAL_HELP_ID_COMMAND_LINK" if form in (help_links or {})
                                         else "EXACT_NORMALISED_FILENAME_CANDIDATE")
            definition["candidate_functions"] = sorted(set(associations[form]))
            if usable:
                for function in associations[form]:
                    functions[function].setdefault(form, [])
        definitions[form] = definition
        if usable:
            for forms in functions.values():
                if form in forms:
                    tables = definition["tables"]
                    fields = {key for key in forms[form] if not any(key.startswith(name + ".") for name in tables)}
                    fields.update(definition["fields"])
                    fields.update(tables)
                    fields.update(definition.get("records", {}))
                    forms[form] = sorted(fields)
    return definitions, fingerprints


def declared_specs(forms, definitions, documented=None):
    """Combine pinned help examples and inert declarations without guessing columns."""
    specs = dict(parameters=(documented or {}).get("parameters", {}), forms={})
    for form, values in (documented or {}).get("forms", {}).items():
        specs["forms"][form] = dict(values)
    for form, registered_fields in forms.items():
        # Legacy defaults explicitly name record leaves as holes.*.hole even
        # when that small selector has no external GuidoForm file. A wildcard
        # authorizes only its literal leaf, never arbitrary caller field names.
        registered_records = {}
        for field in registered_fields:
            match = re.fullmatch(r"([A-Za-z][A-Za-z0-9_]*)\.\*\.([A-Za-z][A-Za-z0-9_]*)", field)
            if match:
                registered_records.setdefault(match[1], {})[match[2]] = "scalar"
        for name, leaves in registered_records.items():
            specs["forms"].setdefault(form, {}).setdefault(name,
                dict(record_fields=leaves, record_action=False,
                     evidence_kind="EXACT_REGISTERED_WILDCARD_LEAVES"))
        definition = definitions.get(form, {})
        if not definition.get("literal_parameters_available"):
            continue
        fields = specs["forms"].setdefault(form, {})
        if any(isinstance(fields.get(key), dict) and ("columns" in fields[key] or "record_fields" in fields[key])
                for key in definition["fields"]):
            raise ValueError("Help and installed form disagree on scalar/table structure")
        fields.update({key: dict(kind="scalar", metadata=value) for key, value in definition["fields"].items()})
        for key, record in definition.get("records", {}).items():
            previous = fields.get(key)
            if previous is not None and previous != record:
                raise ValueError("Help and installed form disagree on named record structure")
            fields[key] = record
        for key, examples in (documented or {}).get("numeric_attribute_examples", {}).get(form, {}).items():
            if key in definition["fields"]:
                fields[key]["metadata"] = dict(fields[key]["metadata"],
                    numeric_or_attribute=True, attribute_examples=list(examples))
        for key, table in definition["tables"].items():
            columns = list(table["columns"])
            previous = fields.get(key)
            if isinstance(previous, dict) and "record_fields" in previous:
                # Native recordings also serialize GuidoTable rows as named
                # records (for example AUTOPLOT's planesToPlot). Retain only
                # the exact source-pinned leaves, with current widget bounds.
                if (previous.get("record_action") is True
                        or not set(previous["record_fields"]) <= set(columns)):
                    raise ValueError("Help and installed form disagree on record/table structure")
                fields[key] = dict(previous, record_definitions={
                    name: table["columns"][name] for name in previous["record_fields"]})
                continue
            if previous is not None and (not isinstance(previous, dict) or "columns" not in previous):
                raise ValueError("Help and installed form disagree on scalar/table structure")
            fields[key] = dict(columns=columns, column_definitions=table["columns"])
            if previous is not None and previous.get("nullable_columns"):
                fields[key]["nullable_columns"] = list(previous["nullable_columns"])
            # Recorded native tables may include hidden columns or only one
            # dependency-controlled GUI view. Admit that exact pinned layout,
            # never arbitrary subsets, unions or reordered columns. Shared
            # column constraints still come from the installed declarations.
            if previous is not None and previous["columns"] != columns:
                fields[key]["alternative_columns"] = [previous["columns"]]
    return specs if specs["forms"] or specs["parameters"] else None


def parse_command_aliases(raw):
    """Read installed literal alias pairs; never interpret an alias as code."""
    text = metadata_text(raw)
    aliases = {}
    pair = re.compile(r'^\s*"([^"\r\n]{1,120})"\s+"([^"\r\n]{1,120})"\s*(?:#.*)?$')
    for line in text.splitlines():
        match = pair.fullmatch(line)
        if not match:
            continue
        alias, function = (value.strip() for value in match.groups())
        if not alias or not NAME.fullmatch(function) or re.search(r"\.(?:TCL|TBC|PY|PS1|BAT|CMD|EXE|DLL)\b", function):
            continue
        aliases.setdefault(function, set()).add(alias)
    return {function: sorted(values) for function, values in sorted(aliases.items())}




def parse_ui_commands(raw):
    """Read only literal, argument-free server actions and their own UI labels."""
    entries = []
    control = re.compile(r"Guido[A-Za-z]+\s+[A-Za-z0-9_]+\s+\{(.*)\}\s*", re.S)
    container = re.compile(r"set\s+[A-Za-z0-9_]+_items\s+\{(.*)\}\s*", re.S)
    action = re.compile(r'-command\s+server\s+"([^"\\\r\n]+)"\s*')
    label = re.compile(r'-(?:tip|label|caption)\s+"([^"\\$\[\]\r\n]{1,160})"\s*')

    def walk(text, first_line=1):
        for local_line, command in _resource_commands(text):
            match = control.fullmatch(command)
            if not match:
                wrapper = container.fullmatch(command)
                if wrapper:
                    walk(wrapper[1], first_line + local_line - 1 + command[:wrapper.start(1)].count("\n"))
                continue
            body, origin = match[1], first_line + local_line - 1 + command[:match.start(1)].count("\n")
            actions, labels = [], set()
            for body_line, prop in _resource_commands(body):
                candidate, caption = action.fullmatch(prop), label.fullmatch(prop)
                function = candidate[1].upper() if candidate else ""
                if (NAME.fullmatch(function)
                        and not re.search(r"\.(?:TCL|TBC|PY|PS1|BAT|CMD|EXE|DLL)\b", function)):
                    actions.append((function, origin + body_line - 1))
                if caption:
                    labels.add(caption[1])
            for function, command_line in actions:
                entries.append(dict(function_name=function, line=command_line, aliases=sorted(labels)))
            walk(body, origin)

    walk(metadata_text(raw))
    return entries


def body_for(function, forms, catalogue, parameters=None, parameter_specs=None, mode="interactive", *, finite_graphics=False):
    if not isinstance(function, str) or function not in catalogue or blocked_function(function):
        raise ValueError("Use an eligible installed form function; system/global settings and executable scripts are excluded")
    return render_body(catalogue[function], forms, parameters, parameter_specs, mode, finite_graphics=finite_graphics)


def _literal_values(forms, parameters):
    """Yield scalar fields, including columns inside explicitly supplied tables."""
    maps = [parameters or {}]
    for values in (forms or {}).values():
        maps.extend(values if isinstance(values, list) else [values])
    for values in maps:
        for key, value in values.items():
            if isinstance(value, dict):
                if set(value) == {"records"}:
                    for row in value["records"]:
                        yield from row.items()
                else:
                    for row in value["rows"]:
                        yield from zip(value["columns"], row)
            else:
                yield key, value


def _validate_locations(cwd, forms, parameters):
    owned = Path(cwd).resolve()
    for key, value in _literal_values(forms, parameters):
        if not isinstance(value, str) or not value:
            continue
        value = value.strip()
        if value.startswith("//"):
            raise ValueError("Native parameters cannot use network file locations")
        if (Path(value).is_absolute() or ".." in value.replace("\\", "/").split("/")
                or re.search(r"(?:location|path|file|fname|file_name|filename|directory|loc|dbname|db_nam|dbcpname)$", key, re.I)):
            candidate = Path(value) if Path(value).is_absolute() else owned / value
            if not candidate.resolve().is_relative_to(owned):
                raise ValueError("Native parameter file locations must stay within this owned work-copy directory")


def result_for(directory, record):
    path = directory / "native-result.json"
    if not path.exists():
        return None
    if not path.resolve().is_relative_to(directory.resolve()) or path.stat().st_size > 131072:
        raise ValueError("Native function receipt escapes its directory or is too large")
    result = json.loads(path.read_text(encoding="utf8"))
    expected = {k: record[k] for k in ("session_id", "command_id", "function_name", "catalog_sha256")}
    if any(result.get(k) != value for k, value in expected.items()) or type(result.get("catch_code")) is not int:
        raise ValueError("Native function receipt identity changed; preserve and reconcile it")
    encoded = result.get("result_utf8_hex")
    if not isinstance(encoded, str) or len(encoded) > 65536 or not re.fullmatch(r"(?:[0-9a-fA-F]{2})*", encoded):
        raise ValueError("Native function receipt has invalid result encoding")
    decoded = bytes.fromhex(encoded).decode("utf8")
    api = None
    ok = result["catch_code"] == 0 and decoded == "0"
    if record.get("native_kind") == "scl_api" and result["catch_code"] == 0:
        api = json.loads(decoded)
        if not isinstance(api, dict) or api.get("program_state") not in {"SUCCEEDED", "API_ERROR"} or not isinstance(api.get("steps"), list):
            raise ValueError("Native API receipt does not have its expected result structure")
        expected_ids = [step["id"] for step in record["intent"]["program"]]
        if [step.get("id") for step in api["steps"]] != expected_ids[:len(api["steps"])]:
            raise ValueError("Native API step receipts do not match this original program")
        ok = api["program_state"] == "SUCCEEDED" and len(api["steps"]) == len(expected_ids)
        for step in api["steps"]:
            values = [step["result"]] + [item["value"] for item in step["outputs"]]
            for value in values:
                if not isinstance(value.get("value_utf8_hex"), str) or not re.fullmatch(r"(?:[0-9a-f]{2})*", value["value_utf8_hex"]):
                    raise ValueError("Native API value has invalid UTF8 hex")
                value["text"] = bytes.fromhex(value["value_utf8_hex"]).decode("utf8", errors="replace" if value.get("truncated") else "strict")
    parsed = dict(state="RETURNED_OK" if ok else "RETURNED_ERROR_OR_CANCELLED",
                catch_code=result["catch_code"], native_result=decoded[:2048], native_receipt=str(path),
                result_is_not_artifact_or_geology_validation=True)
    if api is not None:
        parsed["api_result"] = api
    return parsed


def pending_function(root, session_id):
    base = Path(root).resolve() / "runs/java-controls" / identifier(session_id, 100) / "functions"
    if not base.resolve().is_relative_to(Path(root).resolve()):
        raise ValueError("Native function state escapes the installation")
    if not base.exists():
        return False
    for path in base.glob("*/command.json"):
        if not path.resolve().is_relative_to(base.resolve()):
            raise ValueError("Native function command is redirected")
        record = json.loads(path.read_text(encoding="utf8"))
        if record.get("state") not in TERMINAL and result_for(path.parent, record) is None:
            return True
    return False


class NativeFunctionService:
    def __init__(self, root, controls, catalogue_path=None, client_factory=None, help_library=None, graphics_reader=None):
        self.root, self.controls = Path(root).resolve(), controls
        self.catalogue_path = Path(catalogue_path) if catalogue_path else surpac_executable(self.root).parents[2] / "share/etc/sysdefaults.ssi"
        self.client_factory = client_factory or (lambda identity: NativeSessionClient(identity, timeout=900))
        self._threads = {}
        self._file_fingerprints = FileFingerprintCache(min_cache_bytes=65_536)
        self.help_library = help_library
        self.graphics_reader = graphics_reader or self._read_graphics_object

    def stage_inputs(self, session_id, command_id, files, ddb_encoding=None,
                     dxf_coordinate_unit=None, dxf_unit_evidence=None):
        from .native_workspace import copy_inputs
        from .session_commands import SessionCommands
        binding, _ = owned_binding(self.root, session_id)
        manager = SessionCommands(self.root, session_id, None)
        return copy_inputs(self.root, manager, binding["cwd"], identifier(command_id), files,
                           ddb_encoding=ddb_encoding, dxf_coordinate_unit=dxf_coordinate_unit,
                            dxf_unit_evidence=dxf_unit_evidence,
                            stope_dtd=surpac_executable(self.root).parent / 'StopeOptimization/Resources/STOPEOPT_Activity.dtd')

    def app_catalog(self, query="", limit=8):
        from .native_apps import catalogue
        return catalogue(self.catalogue_path.parents[1] / "resource/scripts", query, limit)

    def app_call(self, session_id, command_id, function_name, script, source_sha256,
                 parameters, database_definition=None):
        """Invoke a literal installed GuidoApp with data, without sourcing its UI script."""
        from .native_apps import script_path, declarations, compile_native_call
        from .native_workspace import verify_database_context
        directory = self._directory(session_id, command_id)
        intent = dict(kind="guido_app", function_name=function_name, script=script,
            source_sha256=source_sha256, parameters=parameters, database_definition=database_definition)
        with self.controls._serial(session_id):
            if (directory / "command.json").exists():
                prior = json.loads((directory / "command.json").read_text(encoding="utf8"))
                if prior["intent"] != intent:
                    raise ValueError("This command ID belongs to another application intent")
                return self._reconcile(directory, prior)
        path = script_path(self.catalogue_path.parents[1] / "resource/scripts", script)
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != source_sha256:
            raise ValueError("Installed application source changed; rediscover before invocation")
        specs = [item for item in declarations(raw.decode('utf8', errors='replace'))
                 if item['function_name'] == function_name]
        if len(specs) != 1:
            raise ValueError("Select one eligible literal GuidoApp in the pinned installed source")
        binding, launch = owned_binding(self.root, session_id)
        if not launch.get('java_accessibility_enabled'):
            raise ValueError("Use an owned Java-enabled work copy")
        namespace = "::surpac_app_" + hashlib.sha256((session_id+command_id).encode()).hexdigest()[:20]
        compiled = compile_native_call(specs[0], parameters, namespace)
        for key, value in parameters.items():
            for item in value if isinstance(value, list) else [value]:
                _validate_locations(binding['cwd'], None, {key: item})
        context, guard = None, ''
        if specs[0]['requires_database'] or database_definition is not None:
            context = verify_database_context(self.root, session_id, binding['cwd'])
            selected = (Path(binding['cwd']) / (database_definition or '')).resolve()
            if selected not in {Path(item['ddb']).resolve() for item in context}:
                raise ValueError("Select exactly one staged or verified-created database definition")
            if sum(Path(item['ddb']).stem.casefold() == selected.stem.casefold() for item in context) != 1:
                raise ValueError("Database identity is ambiguous across copied definitions with the same basename")
            # The literal class/member contracts are the same documented APIs
            # used by the generic SCL database identity guard.
            guard = ('if {[sclDatabases SclCountItems] != 1} {error {Expected exactly one selected database}}\n'
                'sclDatabases SclGetItem _selected_db 0\n'
                'if {[$_selected_db SclGetId] ne ' + literal(selected.stem) +
                '} {error {Native database identity differs from the selected copy}}\n')
        self.controls.begin(session_id)
        with self.controls._serial(session_id):
            if (directory / 'command.json').exists() or pending_function(self.root, session_id):
                raise ValueError("Another native task is pending; reconcile it first")
            directory.mkdir(parents=True, exist_ok=False)
            record = dict(schema='surpac-native-function/v1', native_kind='guido_app',
                session_id=session_id, command_id=command_id, function_name=function_name,
                catalog_sha256=source_sha256, intent=intent, identity=binding['identity'],
                owned_cwd=binding['cwd'], native_namespace=namespace,
                source_evidence=dict(path=str(path), source_sha256=source_sha256,
                    app_line=specs[0]['line'], vendor_source_executed=False),
                copied_database_context=context,
                physical_input_sent=False, input_desktop_switch_sent=False,
                next_action='Get this exact command with function_get; inspect native reports and database readback before accepting the outcome.')
            return self._prepare_and_start(directory, record, '', compiled_script=guard + compiled)

    def scl_call(self, session_id, command_id, program, sources, expected_targets=None):
        """Submit a data-only documented SCL program on the same owned channel."""
        from .native_scl_program import compile_program
        from .help_library import CleanHTMLParser, HelpLibrary
        directory = self._directory(session_id, command_id)
        intent = dict(kind="scl_api", program=program, sources=sources)
        if expected_targets is not None:
            intent["expected_targets"] = expected_targets
            if not isinstance(expected_targets, list) or len(expected_targets) > 20:
                raise ValueError("Supply at most20 fresh native String target digests")
            for target in expected_targets:
                if (not isinstance(target, dict) or set(target) != {"layer", "digest"}
                        or not isinstance(target["layer"], str) or not target["layer"]
                        or not re.fullmatch(r"[0-9a-f]{64}", target["digest"])):
                    raise ValueError("Each expected target needs its native layer and exact fresh digest")
        with self.controls._serial(session_id):
            if (directory / "command.json").exists():
                prior = json.loads((directory / "command.json").read_text(encoding="utf8"))
                if prior["intent"] != intent:
                    raise ValueError("This native command ID belongs to another intent; reconcile it instead of replaying")
                return self._reconcile(directory, prior)
        binding, launch = owned_binding(self.root, session_id)
        if not launch.get("java_accessibility_enabled"):
            raise ValueError("Use an owned Java-enabled copy for native program coordination")
        if not isinstance(sources, list) or not 1 <= len(sources) <= 20:
            raise ValueError("Use1..20 pinned installed SCL help citations")
        evidence, documents = [], []
        for source in sources:
            text, proof = _load_help_source(self.root, source, self.help_library)
            parser = CleanHTMLParser()
            parser.feed(text)
            parser.close()
            evidence.append(proof)
            documents.append(dict(document_id=source["document_id"], source_sha256=source["source_sha256"],
                                  text="\n".join(parser.lines)))
        namespace = "::surpac_scl_" + hashlib.sha256((session_id + command_id + str(binding["identity"]["start_time"])).encode()).hexdigest()[:20]
        compiled = compile_program(program, documents, binding["cwd"], namespace)
        database_context = None
        if compiled["requires_database"]:
            from .native_workspace import verify_database_context
            database_context = verify_database_context(self.root, session_id, binding["cwd"])
        database_guard_evidence = None
        if compiled.get("database_open_guards"):
            allowed = {Path(item["ddb"]).resolve() for item in database_context}
            if any(Path(item["database_definition"]).resolve() not in allowed for item in compiled["database_open_guards"]):
                raise ValueError("Open exactly a staged or verified-created database definition, not another local file")
            library = self.help_library
            if library is None:
                library = HelpLibrary(self.root, surpac_executable(self.root).parents[2] / "share/refman/english", version="Surpac 2020")
            citation = library.read("Content/Surpac/scl/databases.htm", start_line=1, max_lines=1)
            guard_source = {"document_id": citation["document_id"], "source_sha256": citation["source_sha256"]}
            guard_text, database_guard_evidence = _load_help_source(self.root, guard_source, library)
            guard_parser = CleanHTMLParser()
            guard_parser.feed(guard_text)
            guard_text = "\n".join(guard_parser.lines)
            if not re.search(r"sclDatabases\s+SclCountItems", guard_text) or "SclGetId" not in guard_text:
                raise ValueError("Installed documentation does not establish the native database identity guard")
        source_sha = hashlib.sha256(json.dumps(sources, sort_keys=True).encode()).hexdigest()
        self.controls.begin(session_id)
        with self.controls._serial(session_id):
            if (directory / "command.json").exists() or pending_function(self.root, session_id):
                raise ValueError("Another native task is pending/reserved; get the original receipt first")
            directory.mkdir(parents=True, exist_ok=False)
            try:
                for target in expected_targets or []:
                    actual = self._read_graphics_object(session_id, target["layer"], directory / "target", binding["identity"])
                    if actual["digest"] != target["digest"]:
                        raise ValueError("Stale native target: refresh the object and plan a new program")
            except Exception as error:
                rejected = dict(schema="surpac-native-function/v1", session_id=session_id, command_id=command_id,
                    function_name="SCL API", catalog_sha256=source_sha, intent=intent,
                    state="REJECTED_BEFORE_NATIVE", commit_state=NOT_SUBMITTED, native_submitted=False, error=str(error),
                    next_action="Native program was NOT submitted. Observe/end the idle control lease, refresh targets and use a new command ID.")
                atomic_write_json(directory / "command.json", rejected)
                return rejected
            record = dict(schema="surpac-native-function/v1", native_kind="scl_api", session_id=session_id,
                command_id=command_id, function_name="SCL API", catalog_sha256=source_sha, intent=intent,
                identity=binding["identity"], owned_cwd=binding["cwd"], source_evidence=evidence,
                called_names=compiled["called_names"], native_namespace=namespace,
                database_open_guards=compiled.get("database_open_guards", []),
                database_guard_evidence=database_guard_evidence,
                copied_database_context=database_context,
                physical_input_sent=False, input_desktop_switch_sent=False,
                next_action="Reconcile this same ID with function_get; finish controls only after native return. Inspect API step errors and actual saved artifacts before claiming task completion.")
            return self._prepare_and_start(directory, record, "", compiled_script=compiled["script"])

    def _read_graphics_object(self, session_id, layer, directory, identity):
        """Trusted read inside our GUI lease, before starting any native function.

        Public object reads remain excluded by that lease. This internal reader
        uses the same validated dispatcher and a bounded read-only RPC budget.
        """
        from .session_commands import SessionCommands, dispatcher_invoker
        manager = SessionCommands(self.root, session_id,
            dispatcher_invoker(NativeSessionClient(SessionIdentity(**identity), timeout=15), self.root))
        # The native dispatcher accepts receipts only beneath its bound session
        # runtime, not beneath the separate Java-controls command directory.
        snapshot_dir = manager.directory / ("fn-" + hashlib.sha256((str(directory) + ":" + layer).encode("utf8")).hexdigest()[:12])
        snapshot_dir.mkdir(parents=True, exist_ok=True)
        return manager._object(layer, snapshot_dir)

    def _catalogue(self):
        if self.catalogue_path.stat().st_size > 4 * 1024 * 1024:
            raise ValueError("Installed form metadata is unexpectedly large")
        raw = self.catalogue_path.read_bytes()
        functions = parse_catalogue(raw.decode("utf8"))
        original_sha = hashlib.sha256(raw).hexdigest()
        sources = [dict(kind="form_defaults", path=str(self.catalogue_path), sha256=original_sha)]
        # Native2020 Ring creation uses the common database-name form. Its
        # own defaults registry omits that shared form, while the shipped DHL
        # registry explicitly declares it. This versioned adapter was checked
        # against actual Ring creation; it grants only the existing dbname
        # field, not arbitrary forms or connection parameters.
        shared_name = functions.get("DHL DATABASE DEFINITION", {}).get("frm10010", [])
        ring_forms = functions.get("RING DATABASE DEFINITION")
        if ring_forms is not None and "frm10010" not in ring_forms and "dbname" in shared_name:
            ring_forms["frm10010"] = ["dbname"]
            contract = dict(function_name="RING DATABASE DEFINITION", form_id="frm10010",
                            fields=["dbname"], source_function="DHL DATABASE DEFINITION", version="2020")
            sources.append(dict(kind="versioned_shared_form_contract", path="Surpac2020.shared-database-name-form",
                sha256=hashlib.sha256(json.dumps(contract, sort_keys=True).encode()).hexdigest(), contract=contract))
        aliases = {}
        for name in ("commands.mst", "commandsCN.mst"):
            path = self.catalogue_path.with_name(name)
            if not path.is_file():
                continue
            if path.stat().st_size > 4 * 1024 * 1024:
                raise ValueError("Installed command metadata is unexpectedly large")
            contents = path.read_bytes()
            sources.append(dict(kind="command_aliases", path=str(path), sha256=hashlib.sha256(contents).hexdigest()))
            for function, names in parse_command_aliases(contents).items():
                functions.setdefault(function, {})
                aliases.setdefault(function, set()).update(names)
        ui_sources, resources = {}, []
        scripts = self.catalogue_path.parent.parent / "resource/scripts"
        if self.catalogue_path.parent.name.lower() == "etc" and scripts.is_dir():
            for folder in ("menus", "toolbars"):
                for path in sorted((scripts / folder).glob("*.tcl")):
                    if not path.resolve().is_relative_to(scripts.resolve()) or path.stat().st_size > 4 * 1024 * 1024:
                        raise ValueError("Installed UI resource is redirected or unexpectedly large")
                    contents = path.read_bytes()
                    relative = path.relative_to(scripts).as_posix()
                    digest = hashlib.sha256(contents).hexdigest()
                    resources.append((relative, digest))
                    for entry in parse_ui_commands(contents):
                        function = entry["function_name"]
                        functions.setdefault(function, {})
                        aliases.setdefault(function, set()).update(entry["aliases"])
                        ui_sources.setdefault(function, []).append(dict(path=relative, line=entry["line"], sha256=digest))
            if resources:
                resource_sha = hashlib.sha256(json.dumps(resources, separators=(",", ":")).encode("utf8")).hexdigest()
                sources.append(dict(kind="native_ui_resources", path=str(scripts), sha256=resource_sha, files=len(resources)))
        from .native_form_links import help_form_links
        help_links, help_proofs = help_form_links(scripts.parent / "forms",
            self.catalogue_path.parent.parent / "refman/english",
            {name for name in functions if not blocked_function(name)}, metadata_text)
        form_definitions, form_fingerprints = declared_forms(functions, scripts.parent / "forms", help_links)
        for form, definition in form_definitions.items():
            links = [proof for proof in help_proofs if proof['form_context'] == form]
            if links:
                definition['help_associations'] = links
        if help_proofs:
            proof_sha = hashlib.sha256(json.dumps(help_proofs, sort_keys=True, separators=(',', ':')).encode('utf8')).hexdigest()
            sources.append(dict(kind='native_form_help_links',
                path=str(self.catalogue_path.parent.parent / 'refman/english/Data/Alias.xml'),
                sha256=proof_sha, links=len(help_proofs),
                provenance='Exact Guido help_id → installed alias map → explicit official Function Chooser/Name'))
        if form_fingerprints:
            form_sha = hashlib.sha256(json.dumps(form_fingerprints, separators=(",", ":")).encode("utf8")).hexdigest()
            sources.append(dict(kind="native_form_declarations", path=str(scripts.parent / "forms"),
                                sha256=form_sha, files=len(form_fingerprints)))
        fingerprints = [(Path(source["path"]).name, source["sha256"]) for source in sources]
        sha = original_sha if len(sources) == 1 else hashlib.sha256(json.dumps(fingerprints, separators=(",", ":")).encode("utf8")).hexdigest()
        return dict(sorted(functions.items())), sha, dict(sources=sources, aliases={fn: sorted(values) for fn, values in aliases.items()},
                                                        ui_sources=ui_sources, form_definitions=form_definitions)

    def _documented_command(self, catalogue, function_name, source):
        if (not isinstance(function_name, str) or not NAME.fullmatch(function_name)
                or blocked_function(function_name) or re.search(r'\.(?:TCL|TBC|PY|PS1|BAT|CMD|EXE|DLL)\b', function_name)):
            raise ValueError('This is not an eligible literal native function')
        evidence = load_command_source(self.root, function_name, source, library=self.help_library)
        catalogue.setdefault(function_name, {})
        return evidence

    def catalog(self, query="", limit=8, offset=0, expected_catalog_sha256=None, parameter_source=None, command_source=None):
        if (not isinstance(query, str) or len(query) > 120 or type(limit) is not int or not 1 <= limit <= 20
                or type(offset) is not int or offset < 0):
            raise ValueError("Use a short literal catalogue query, limit1-20 and a nonnegative integer offset")
        if offset and expected_catalog_sha256 is None:
            raise ValueError("Later catalogue pages require expected_catalog_sha256 from the first page")
        if query.lower().startswith("form:"):
            if parameter_source is not None or command_source is not None:
                raise ValueError("Search form:keyword first, then use its citation with an exact native function name")
            from .installed_forms import search_forms
            return search_forms(self.catalogue_path.parent.parent / "resource/forms", query[5:].strip(),
                                limit, offset, expected_catalog_sha256)
        catalogue, sha, metadata = self._catalogue()
        if expected_catalog_sha256 is not None and expected_catalog_sha256 != sha:
            raise ValueError("Native catalogue changed; restart discovery from the first page")
        command_evidence = None
        if command_source is not None:
            command_evidence = self._documented_command(catalogue, query, command_source)
        words = query.upper().split()
        matches = [dict(function_name=fn, forms=forms, open_supported=not blocked_function(fn),
                        aliases=metadata["aliases"].get(fn, [])[:12],
                        aliases_truncated=len(metadata["aliases"].get(fn, [])) > 12,
                        ui_sources=metadata["ui_sources"].get(fn, [])[:8],
                        ui_sources_truncated=len(metadata["ui_sources"].get(fn, [])) > 8,
                        invocation="INTERACTIVE_KNOWN_FORMS" if forms else "NATIVE_DEFAULT_UI",
                        requires_copied_database_context=bool(DATABASE_FUNCTION.search(fn)),
                        status="DISCOVERED_METADATA_NOT_EXECUTION_VERIFIED")
                   for fn, forms in catalogue.items()
                   if all(word in (fn + " " + " ".join(metadata["aliases"].get(fn, []))).upper() for word in words)]
        exact = " ".join(query.upper().split())
        matches.sort(key=lambda entry: (
            0 if entry["function_name"] == exact else
            1 if exact and any(" ".join(alias.upper().split()) == exact
                              for alias in metadata["aliases"].get(entry["function_name"], [])) else 2,
            entry["function_name"]))
        page = matches[offset:offset + limit]
        for entry in page:
            if command_evidence and entry['function_name'] == query:
                entry.update(command_source=command_source, command_evidence=command_evidence)
            entry["form_definitions"] = {form: metadata["form_definitions"][form] for form in entry["forms"]
                                         if form in metadata["form_definitions"]}
            entry["parameter_schema"] = declared_specs(entry["forms"], entry["form_definitions"])
        if parameter_source is not None:
            matches = [entry for entry in matches if query.strip().upper() == entry["function_name"]]
            if len(matches) != 1:
                raise ValueError("Use an exact canonical function name. If absent from the legacy catalog, also supply command_source from hash-pinned installed help or a literal official tutorial; parameter_source alone declares fields, not commands")
            page = matches[offset:offset + limit]
            specs, source = load_parameter_specs(self.root, matches[0]["function_name"], parameter_source,
                                                library=self.help_library,
                                                forms_dir=self.catalogue_path.parent.parent / "resource/forms",
                                                catalogue_forms=matches[0]['forms'])
            for entry in page:
                entry.update(parameter_schema=declared_specs(entry["forms"], entry["form_definitions"], specs),
                             parameter_source=parameter_source, parameter_evidence=source)
        next_offset = offset + len(page) if offset + len(page) < len(matches) else None
        return dict(source=str(self.catalogue_path), catalog_sha256=sha, functions_discovered=len(catalogue),
                    catalog_sources=metadata["sources"],
                    form_mappings=sum(len(forms) for forms in catalogue.values()), matches=page,
                    total_matches=len(matches), offset=offset, returned_count=len(page), next_offset=next_offset,
                    truncated=next_offset is not None, metadata_is_not_full_schema=True,
                    licence_or_module_proof=False, vendor_metadata_distributed=False,
                    common_graphics_parameters=describe_graphics_parameters(),
                    next_action="Read matching installed help and form_definitions. Use the returned literal parameter_schema, machine enum values and numeric bounds. Missing or dynamic fields require actual interactive inspection; do not guess. Exact official examples may add parameters through document_id/source_sha256. Repeated forms accept ordered field maps.")

    def _directory(self, session_id, command_id):
        directory = self.controls._directory(identifier(session_id, 100)) / "functions" / identifier(command_id)
        if not directory.resolve().is_relative_to(self.root):
            raise ValueError("Native function path is redirected outside this installation")
        if len(str(directory / "native-result.json")) > 240:
            raise ValueError("Use a shorter command ID for the native Windows path limit")
        return directory

    def _files(self, cwd):
        """Observe only top-level engineering outputs in this owned working copy."""
        base = Path(cwd).resolve(strict=True)
        if not base.is_relative_to(self.root):
            raise ValueError("Native output directory escapes this installation")
        found = {}
        for path in base.iterdir():
            if path.name.casefold() in RUNTIME_FILES or not path.is_file():
                continue
            if not path.resolve().is_relative_to(base):
                raise ValueError("Native output file is redirected outside the working copy")
            size, digest = self._file_fingerprints.read(path)
            found[path.name] = dict(artifact=path.relative_to(self.root).as_posix(), bytes=size, sha256=digest)
        return found

    def _capture_files(self, record):
        if "files_observed_since_open" not in record:
            if "before_files" not in record:
                record.update(files_observed_since_open=[], file_observation_boundary="No pre-function snapshot exists in this older receipt; no file-change attribution is available")
                return
            before, after = record["before_files"], self._files(record["owned_cwd"])
            record["files_observed_since_open"] = [dict(change="created" if name not in before else "modified", **info)
                for name, info in after.items() if before.get(name) != info]
            record["files_observed_since_open"].extend(dict(change="removed", **info) for name, info in before.items() if name not in after)
            record["file_observation_boundary"] = "First post-return inventory of regular top-level output files in the owned copy, including unfamiliar native formats; bootstrap, management and process logs are excluded. File changes are not independent causal/geological proof, and nested exports are not inventoried"

    def _reconcile(self, directory, record):
        if record["state"] in TERMINAL and record.get("native_submitted") is False:
            return record
        if record.get("commit_state") == PREPARED:
            if self._executor_stopped(record):
                return self._not_submitted(directory, record, "The executor stopped before RCTL dispatch")
            return record
        macro = directory / "function.tcl"
        if not macro.resolve().is_relative_to(directory.resolve()) or hashlib.sha256(macro.read_bytes()).hexdigest() != record["macro_sha256"]:
            raise ValueError("Native function source changed; preserve the command and do not trust or replay it")
        result = result_for(directory, record)
        if result is not None:
            return self._accept_result(directory, record, result)
        elif record["state"] not in TERMINAL:
            expected = record["identity"]
            actual = _process_identity(expected["pid"])
            if not actual or actual[0] != expected["pid"] or actual[1] != expected["start_time"] or os.path.normcase(os.path.realpath(actual[2])) != os.path.normcase(os.path.realpath(expected["executable"])):
                record.update(state="IDENTITY_NOT_VERIFIED_PARTIAL_PRESERVED", commit_state=OUTCOME_UNKNOWN,
                              next_action="Process identity is no longer verified. Preserve partial outputs and do not replay this command.")
            elif self._executor_stopped(record) or 'commit_state' not in record:
                record.update(state="UNKNOWN", commit_state=OUTCOME_UNKNOWN,
                              next_action="The original request may have effects. Observe the same owned session; do not resend or release its pending function lease.")
            else:
                return record
            atomic_write_json(directory / "command.json", record)
        return record

    def _executor_stopped(self, record):
        thread = self._threads.get((record['session_id'], record['command_id']))
        if thread is not None:
            return not thread.is_alive()
        return process_generation_alive(record.get('executor_pid'), record.get('executor_pid_start_time')) is False

    def _accept_result(self, directory, record, result):
        path = directory / 'command.json'
        previous = dict(record)
        if record.get('error') and record.get('state') not in TERMINAL:
            record['transport_error_before_reconciliation'] = record.pop('error')
        record.update(result)
        if record.get('commit_state') not in {VERIFYING, COMMITTED, VERIFIED_PARTIAL}:
            record['commit_state'] = NATIVE_RETURNED
            atomic_write_json(path, record)
            record['commit_state'] = VERIFYING
            atomic_write_json(path, record)
        self._capture_files(record)
        self._reconcile_database_creation(record)
        record['commit_state'] = COMMITTED if record['state'] == 'RETURNED_OK' else VERIFIED_PARTIAL
        record['next_action'] = ('The native function has returned. Observe the final idle UI, then call surpac_controls_end '
                                 'with this session_id and the returned observation_id. After ENDED, read native objects/artifacts, '
                                 'save and reopen. A native return0 alone does not verify the requested result.')
        if record != previous:
            atomic_write_json(path, record)
        return record

    def _reconcile_database_creation(self, record):
        creation = record.get("database_creation")
        if not creation or record.get("state") not in TERMINAL:
            return
        if record.get("created_database_verified") is False:
            # The independent native return code is read again on every get.
            # A prior artifact failure must not be promoted back to return0.
            record["state"] = "RETURNED_ERROR_OR_CANCELLED"
            return
        if record.get("database_registered") is True:
            return
        if record.get("state") == "RETURNED_OK":
            from .native_workspace import verify_and_register_created_database
            try:
                verify_and_register_created_database(
                    self.root,
                    record["session_id"],
                    Path(record["owned_cwd"]),
                    creation["stem"],
                    creation["dbtyp"],
                    definition_suffix=creation.get("definition_suffix", ".ddb"),
                )
                record["database_registered"] = True
                record["created_database_verified"] = True
            except Exception as err:
                record["state"] = "RETURNED_ERROR_OR_CANCELLED"
                record["created_database_verified"] = False
                record["database_registered"] = False
                record["error"] = f"Created database verification failed: {err}"
        else:
            record["created_database_verified"] = False
            record["database_registered"] = False

    def get(self, session_id, command_id):
        directory = self._directory(session_id, command_id)
        try:
            with self.controls._serial(session_id):
                record = json.loads((directory / "command.json").read_text(encoding="utf8"))
                if record.get("session_id") != session_id or record.get("command_id") != command_id:
                    raise ValueError("Native function command identity changed")
                return self._reconcile(directory, record)
        except ValueError as error:
            if not str(error).startswith("CONTROL_CHANNEL_BUSY:"):
                raise
            record = json.loads((directory / "command.json").read_text(encoding="utf8"))
            if record.get("session_id") != session_id or record.get("command_id") != command_id:
                raise ValueError("Native function command identity changed")
            return dict(record, channel_busy=True,
                next_action="The original request is being reconciled. Read this SAME command ID again; no new native request was sent.")

    def open(self, session_id, command_id, function_name, catalog_sha256, forms=None,
             parameters=None, parameter_source=None, mode="interactive", command_source=None):
        directory = self._directory(session_id, command_id)
        intent = dict(function_name=function_name, catalog_sha256=catalog_sha256, forms=forms or {})
        if parameters is not None:
            intent["parameters"] = parameters
        if parameter_source is not None:
            intent["parameter_source"] = parameter_source
        if command_source is not None:
            intent['command_source'] = command_source
        if mode != "interactive":
            intent["mode"] = mode
        with self.controls._serial(session_id):
            if (directory / "command.json").exists():
                record = json.loads((directory / "command.json").read_text(encoding="utf8"))
                if record.get("intent") != intent:
                    raise ValueError("command_id belongs to another intent; do not resend an uncertain native function")
                return self._reconcile(directory, record)
        catalogue, sha, metadata = self._catalogue()
        if catalog_sha256 != sha:
            raise ValueError("Installed form metadata changed; rediscover before opening a function")
        command_evidence = None
        if command_source is not None:
            command_evidence = self._documented_command(catalogue, function_name, command_source)
        specs, source = None, None
        if parameter_source is not None:
            specs, source = load_parameter_specs(self.root, function_name, parameter_source,
                                                library=self.help_library,
                                                forms_dir=self.catalogue_path.parent.parent / "resource/forms",
                                                catalogue_forms=catalogue.get(function_name, {}))
        specs = declared_specs(catalogue.get(function_name, {}), metadata["form_definitions"], specs)
        graphics = GraphicsParameters(parameters)
        # Validate ordinary fields and all graphic table syntax before acquiring
        # the writer lease. Entity lookup itself happens under that lease below.
        body = body_for(function_name, forms, catalogue, graphics.normal, specs, mode,
                        finite_graphics=bool(graphics.groups))
        binding, launch = owned_binding(self.root, session_id)
        if not launch.get("java_accessibility_enabled"):
            raise ValueError("Native interactive functions need this owned Java-enabled copy")
        _validate_locations(binding["cwd"], forms, graphics.normal)
        stope_projects = []
        if function_name == 'STOPE OPTIMIZER MULTIPLE':
            from .stope_project import validate_stope_project
            projects = [value for key,value in _literal_values(forms, graphics.normal)
                        if key == 'projectFileName' and isinstance(value,str) and value]
            if mode == 'apply' and not projects:
                raise ValueError('Supply explicit owned SSO project XML files before automatic apply')
            for value in projects:
                path = (Path(binding['cwd']) / value).resolve()
                if not path.is_relative_to(Path(binding['cwd']).resolve()):
                    raise ValueError('SSO project must remain in the owned work copy')
                stope_projects.append(validate_stope_project(path, binding['cwd'],
                    surpac_executable(self.root).parent / 'StopeOptimization/Resources/STOPEOPT_Activity.dtd'))
        if function_name == "SAVE RING DEFAULTS":
            form = (forms or {}).get("frm70004", {})
            if isinstance(form, list):
                form = form[0] if len(form) == 1 else {}
            value = form.get("rings_file") if isinstance(form, dict) else None
            if (not isinstance(value, str) or not value.strip()
                    or Path(value).suffix.lower() != ".ssi"
                    or Path(value).name.lower() in {"defaults.ssi", "sysdefaults.ssi", "lastval.ssi",
                        "userdefaults.ssi", "pbdefaults.ssi", "defaults-display.ssi"}):
                raise ValueError("Save ring project data requires one explicit owned rings_file.ssi; application defaults are excluded")
        database_context = None
        database_creation = None
        connection_form = "frm10110" if function_name == "SURVEY DATABASE DEFINITION" else "frm10020"
        is_database_creation = (
            function_name in {"DHL DATABASE DEFINITION", "RING DATABASE DEFINITION", "SURVEY DATABASE DEFINITION"}
            and forms is not None and connection_form in forms
        )
        if is_database_creation:
            def _extract_form(name):
                val = (forms or {}).get(name)
                if isinstance(val, list):
                    if len(val) != 1:
                        raise ValueError("Fresh database creation requires one connection form per context")
                    return val[0] if isinstance(val[0], dict) else {}
                elif isinstance(val, dict):
                    return val
                return {}

            f10010 = _extract_form("frm10010")
            dbname = f10010.get("dbname")
            if not dbname or not isinstance(dbname, str) or not dbname.strip():
                raise ValueError("frm10010 dbname is required for database creation")
            dbname_str = dbname.strip()
            if "/" in dbname_str or "\\" in dbname_str or ":" in dbname_str:
                raise ValueError(f"Database name cannot contain path separators or colons: '{dbname}'")
            if dbname_str.endswith(".") or dbname_str.endswith(" "):
                raise ValueError(f"Database name cannot end with a dot or space: '{dbname}'")
            definition_suffix = ".sdb" if function_name == "SURVEY DATABASE DEFINITION" else ".ddb"
            stem = dbname_str[:-4] if dbname_str.lower().endswith(definition_suffix) else dbname_str
            if not re.match(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$", stem):
                raise ValueError(f"Invalid database name identifier: '{dbname}'")
            is_reserved = getattr(Path(stem), "is_reserved", lambda: False)() or stem.upper() in {
                "CON", "PRN", "AUX", "NUL",
                "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
                "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9"
            }
            if is_reserved:
                raise ValueError(f"Database name cannot be a reserved device name: '{stem}'")
            cwd = Path(binding["cwd"]).resolve()
            target_ddb = (cwd / f"{stem}{definition_suffix}").resolve()
            if not target_ddb.is_relative_to(cwd) or target_ddb.parent != cwd:
                raise ValueError(f"Database target '{stem}' escapes working directory")

            for p in (cwd / f"{stem}.ddb", cwd / f"{stem}.sdb", cwd / f"{stem}.mdb", cwd / f"{stem}.accdb"):
                if p.is_symlink() or (hasattr(p, "is_junction") and p.is_junction()):
                    raise ValueError(f"Database target '{p.name}' already exists or is a symlink/junction")
                if p.exists():
                    raise ValueError(f"Database target '{p.name}' already exists in working directory")

            f10020 = _extract_form(connection_form)
            if f10020.get("odbc_str") not in (None, ""):
                raise ValueError("Local database creation requires an empty ODBC connection string")
            dbtyp_raw = f10020.get("dbtyp")
            if not isinstance(dbtyp_raw, str):
                raise ValueError(f"{connection_form} dbtyp is required")
            dbtyp = dbtyp_raw.strip().lower()
            if dbtyp not in {"access", "access2000"}:
                raise ValueError("Only 'access' and 'access2000' database types are supported for creation")

            forbidden_keys = {"dsn", "odbc", "driver", "connection", "connect", "server", "host", "port", "database_server"}
            for k in f10020.keys():
                if k.lower() in forbidden_keys:
                    raise ValueError(f"Remote DSN/ODBC or custom driver parameter '{k}' is not allowed for local database creation")
            for k, v in f10020.items():
                if isinstance(v, str) and any(f"{forbidden}=" in v.lower() for forbidden in ("dsn", "driver", "server", "connection")):
                    raise ValueError("Remote DSN/ODBC or custom driver parameter is not allowed for local database creation")

            if function_name != "SURVEY DATABASE DEFINITION":
                xyzcal = str(f10020.get("xyzcal", "")).strip().upper()
                if xyzcal != "CALCULATED":
                    raise ValueError("Database definition requires xyzcal='CALCULATED'")

            database_creation = dict(stem=stem, dbtyp=dbtyp)
            if definition_suffix != ".ddb":
                database_creation["definition_suffix"] = definition_suffix
        elif DATABASE_FUNCTION.search(function_name):
            from .native_workspace import verify_database_context
            database_context = verify_database_context(self.root, session_id, binding["cwd"])
        self.controls.begin(session_id)
        with self.controls._serial(session_id):
            if (directory / "command.json").exists():
                raise ValueError("A concurrent request reserved this command; get its original receipt")
            if pending_function(self.root, session_id):
                raise ValueError("Another native function is pending; observe and finish that function first")
            directory.mkdir(parents=True, exist_ok=False)
            resolved_graphics = []
            if graphics.groups:
                try:
                    graphical_body, resolved_graphics = graphics.render(lambda layer:
                        self.graphics_reader(session_id, layer, directory / "target", binding["identity"]))
                    body += "\n" + graphical_body
                    if len(body.encode("utf8")) > 2 * 1024 * 1024:
                        raise ValueError("Split combined native arguments above 2MiB")
                except Exception as error:
                    rejected = dict(schema="surpac-native-function/v1", session_id=session_id,
                        command_id=command_id, function_name=function_name, catalog_sha256=sha,
                        intent=intent, state="REJECTED_BEFORE_NATIVE", commit_state=NOT_SUBMITTED, native_submitted=False,
                        error=str(error), physical_input_sent=False, input_desktop_switch_sent=False,
                        next_action="The native function was NOT submitted. Observe idle UI and end this control lease, read the current target, then plan a new command ID. Reconcile this ID without replay.")
                    atomic_write_json(directory / "command.json", rejected)
                    return rejected
            record = dict(schema="surpac-native-function/v1", session_id=session_id, command_id=command_id,
                          function_name=function_name, catalog_sha256=sha, intent=intent, identity=binding["identity"],
                          catalog_sources=metadata["sources"],
                          parameter_source=parameter_source, parameter_evidence=source,
                          command_source=command_source, command_evidence=command_evidence,
                          parameter_schema=specs, execution_mode=mode,
                          graphics_inputs=list(graphics.groups), resolved_graphics_targets=resolved_graphics,
                          copied_database_context=database_context,
                          stope_project_inputs=stope_projects,
                          owned_cwd=binding["cwd"],
                          next_action="Use controls_observe and the actual form fields. After Apply/Cancel, get this same command, then observe idle and end controls. Native return is not output/geological validation.",
                          physical_input_sent=False, input_desktop_switch_sent=False)
            if database_creation:
                record["database_creation"] = database_creation
            return self._prepare_and_start(directory, record, body)

    @staticmethod
    def _not_submitted(directory, record, error):
        record.update(state='FAILED', commit_state=NOT_SUBMITTED, native_submitted=False, error=str(error),
                      next_action='The RCTL request was not submitted. Observe and end the control lease if idle.')
        atomic_write_json(directory / 'command.json', record)
        return record

    def _prepare_and_start(self, directory, record, body, *, compiled_script=None):
        path = directory / 'command.json'
        pid = os.getpid()
        record.update(state='SUBMITTED', commit_state=PREPARED, native_submitted=False,
                      executor_pid=pid, executor_pid_start_time=read_process_start_time(pid))
        atomic_write_json(path, record)
        try:
            record['before_files'] = self._files(record['owned_cwd'])
            script = directory / 'function.tcl'
            raw = self._macro(directory, record, body, compiled_script=compiled_script).encode('ascii')
            script.write_bytes(raw)
            record['macro_sha256'] = hashlib.sha256(raw).hexdigest()
            atomic_write_json(path, record)
            client = self.client_factory(SessionIdentity(**record['identity']))
            # Older injected clients expose a single request entry. Report their
            # durable handoff at that entry, without waiting for their response.
            ready = None if hasattr(client, 'request_with_dispatch') else threading.Event()
            thread = threading.Thread(target=self._run, args=(directory, record, script, client, ready),
                                      daemon=True, name='surpac-function-' + record['command_id'])
            key = (record['session_id'], record['command_id'])
            self._threads[key] = thread
            thread.start()
        except Exception as error:
            return self._not_submitted(directory, record, error)
        if ready is not None:
            ready.wait()
            return json.loads(path.read_text(encoding='utf8'))
        return record

    @staticmethod
    def _macro(directory, record, body, *, compiled_script=None):
        ns = "::surpac_function_" + hashlib.sha256((record["session_id"] + record["command_id"]).encode()).hexdigest()[:20]
        metadata = {k: record[k] for k in ("session_id", "command_id", "function_name", "catalog_sha256")}
        template = json.dumps(metadata, ensure_ascii=True)[:-1] + ', "catch_code": %d, "result_utf8_hex": "%s"}'
        path = literal((directory / "native-result.json").as_posix())
        prepare_mode = ('if {[SclFunction "TOOL MODE TRADITIONAL" {}] != 0} {error {Cannot enter function-centric graphics mode}}\n'
                        if record.get("graphics_inputs") else "")
        native_call = (prepare_mode + "SclFunction $fn $body" if compiled_script is None else compiled_script)
        selected_file = (record.get("intent", {}).get("parameters") or {}).get("file")
        if (compiled_script is None
                and (record["function_name"] == "AUTOPLOT"
                     or record["function_name"] == "RECALL ANY FILE"
                     and isinstance(selected_file, str)
                     and Path(selected_file).suffix.casefold() == ".dwf")):
            # This macro runs only inside the verified owned process with its
            # private etc/profile copies. Keep DWF display in that same Surpac
            # desktop instead of invoking a host file association/editor.
            native_call = (
                'set _previous_plot_editor [SclSystemOption get plot_editor]\n'
                'set _plot_code [catch {\nSclSystemOption set plot_editor surpac\n' +
                native_call + '\n} _plot_value]\n'
                'set _restore_code [catch {SclSystemOption set plot_editor $_previous_plot_editor} _restore_value]\n'
                'if {$_restore_code != 0} {error "Private plot editor restoration failed: $_restore_value"}\n'
                'if {$_plot_code != 0} {error $_plot_value}\nset _plot_value\n')
        cleanup = ("\ncatch {namespace delete " + record["native_namespace"] + "}\n"
                   if compiled_script is not None else "\n")
        return ("namespace eval " + ns + " {\nset expected_cwd " + literal(Path(record["owned_cwd"]).as_posix()) +
                "\nif {![string equal -nocase [file normalize [pwd]] [file normalize $expected_cwd]]} {error {Owned native working directory changed; reconcile before opening a function}}\n" +
                "set fn " + literal(record["function_name"]) + "\nset body " + literal(body) +
                "\nset code [catch {" + native_call + "} value]" + cleanup + "binary scan [encoding convertto utf-8 $value] H* result_hex\n" +
                "set result [format {" + template + "} $code $result_hex]\nset path " + path +
                "\nset tmp [file join [file dirname $path] .fn-[pid].tmp]\nset f [open $tmp {WRONLY CREAT EXCL}]\n" +
                "fconfigure $f -encoding utf-8 -translation lf\nputs -nonewline $f $result\nclose $f\nfile rename -force $tmp $path\n}\nnamespace delete " + ns + "\n")

    def _run(self, directory, record, script, client=None, ready=None):
        path = directory / 'command.json'
        dispatched = False
        error = None

        def before_send():
            nonlocal dispatched
            # Until this write, readers of PREPARED never change an active
            # executor's receipt. The native send must follow the durable mark.
            atomic_write_json(path, dict(record, commit_state=DISPATCHING, native_submitted=True))
            dispatched = True
            if ready is not None:
                ready.set()

        try:
            if json.loads(path.read_text(encoding='utf8')).get('commit_state') != PREPARED:
                return
            if client is None:
                client = self.client_factory(SessionIdentity(**record['identity']))
            request = 'source ' + literal(script.as_posix())
            if hasattr(client, 'request_with_dispatch'):
                client.request_with_dispatch(request, before_send)
            else:
                before_send()
                client.request(request)
        except Exception as exception:
            error = str(exception)
        finally:
            if ready is not None:
                ready.set()
        if not dispatched:
            self._not_submitted(directory, dict(record), error or 'RCTL dispatch was not entered')
            return
        try:
            with self.controls._serial(record["session_id"]):
                current = json.loads(path.read_text(encoding="utf8"))
                if current['state'] in TERMINAL:
                    return
                try:
                    result = result_for(directory, current)
                except Exception as exception:
                    result, error = None, str(exception)
                if result is not None:
                    self._accept_result(directory, current, result)
                else:
                    current.update(state="UNKNOWN", commit_state=OUTCOME_UNKNOWN,
                                   error=error or "Native request returned without its independent receipt",
                                   next_action="Do not replay. Observe the same owned session and reconcile this original function command.")
                    atomic_write_json(path, current)
        except ValueError as exception:
            if not str(exception).startswith('CONTROL_CHANNEL_BUSY:'):
                raise
            # Native execution already returned. Its independent receipt remains
            # immutable; get() reconciles it when the observation channel is free.
