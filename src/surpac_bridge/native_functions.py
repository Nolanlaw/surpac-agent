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

from .gui_control import write_json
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
BLOCKED = re.compile(r"\b(?:MACRO|PLAYBACK|SHELL|EXECUTE|SYSTEM|DEFAULTS?|PROFILES?|LICEN[CS]E|CONFIG(?:URATION)?|INSTALL|DIRECTORY|ENVIRONMENT|ODBC|SQL)\b|^(?:EXIT|QUIT|EXIT SURPAC|SURPAC EXIT)$")
DATABASE_FUNCTION = re.compile(r"\b(?:DATABASE|DB|DHL)\b")
TERMINAL = {"RETURNED_OK", "RETURNED_ERROR_OR_CANCELLED", "REJECTED_BEFORE_NATIVE"}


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


def declared_forms(functions, forms_dir):
    """Read only installed, mapped form files; no Tcl execution or callbacks."""
    definitions, fingerprints, total = {}, [], 0
    for form in sorted({form for forms in functions.values() for form in forms}):
        if not re.fullmatch(r"frm\d+", form):
            continue
        path = forms_dir / (form[3:] + ".tcl")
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
        usable = not any(item["type"] in unusable for item in definition["unsupported"])
        definition["literal_parameters_available"] = usable
        definition["literal_parameter_scope"] = "LITERAL_DECLARATIONS_ONLY"
        definitions[form] = definition
        if usable:
            for forms in functions.values():
                if form in forms:
                    tables = definition["tables"]
                    fields = {key for key in forms[form] if not any(key.startswith(name + ".") for name in tables)}
                    fields.update(definition["fields"])
                    fields.update(tables)
                    forms[form] = sorted(fields)
    return definitions, fingerprints


def declared_specs(forms, definitions, documented=None):
    """Combine pinned help examples and inert declarations without guessing columns."""
    specs = dict(parameters=(documented or {}).get("parameters", {}), forms={})
    for form, values in (documented or {}).get("forms", {}).items():
        specs["forms"][form] = dict(values)
    for form in forms:
        definition = definitions.get(form, {})
        if not definition.get("literal_parameters_available"):
            continue
        fields = specs["forms"].setdefault(form, {})
        if any(isinstance(fields.get(key), dict) and "columns" in fields[key] for key in definition["fields"]):
            raise ValueError("Help and installed form disagree on scalar/table structure")
        fields.update({key: dict(kind="scalar", metadata=value) for key, value in definition["fields"].items()})
        for key, table in definition["tables"].items():
            columns = list(table["columns"])
            previous = fields.get(key)
            if previous is not None and (not isinstance(previous, dict) or previous.get("columns") != columns):
                raise ValueError("Help and installed table columns disagree; inspect the actual form")
            fields[key] = dict(columns=columns, column_definitions=table["columns"])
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
                if candidate and NAME.fullmatch(candidate[1]):
                    actions.append((candidate[1], origin + body_line - 1))
                if caption:
                    labels.add(caption[1])
            for function, command_line in actions:
                entries.append(dict(function_name=function, line=command_line, aliases=sorted(labels)))
            walk(body, origin)

    walk(metadata_text(raw))
    return entries


def body_for(function, forms, catalogue, parameters=None, parameter_specs=None, mode="interactive", *, finite_graphics=False):
    if not isinstance(function, str) or function not in catalogue or BLOCKED.search(function):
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
        self.help_library = help_library
        self.graphics_reader = graphics_reader or self._read_graphics_object

    def stage_inputs(self, session_id, command_id, files, ddb_encoding=None):
        from .native_workspace import copy_inputs
        from .session_commands import SessionCommands
        binding, _ = owned_binding(self.root, session_id)
        manager = SessionCommands(self.root, session_id, None)
        return copy_inputs(self.root, manager, binding["cwd"], identifier(command_id), files,
                           ddb_encoding=ddb_encoding)

    def scl_call(self, session_id, command_id, program, sources, expected_targets=None):
        """Submit a data-only documented SCL program on the same owned channel."""
        from .native_scl_program import compile_program
        from .help_library import CleanHTMLParser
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
                    state="REJECTED_BEFORE_NATIVE", native_submitted=False, error=str(error),
                    next_action="Native program was NOT submitted. Observe/end the idle control lease, refresh targets and use a new command ID.")
                write_json(directory / "command.json", rejected)
                return rejected
            record = dict(schema="surpac-native-function/v1", native_kind="scl_api", session_id=session_id,
                command_id=command_id, function_name="SCL API", catalog_sha256=source_sha, intent=intent,
                identity=binding["identity"], owned_cwd=binding["cwd"], source_evidence=evidence,
                called_names=compiled["called_names"], native_namespace=namespace,
                copied_database_context=database_context, native_submitted=True,
                before_files=self._files(binding["cwd"]), state="SUBMITTED", executor_pid=os.getpid(),
                physical_input_sent=False, input_desktop_switch_sent=False,
                next_action="Reconcile this same ID with function_get; finish controls only after native return. Inspect API step errors and actual saved artifacts before claiming task completion.")
            script = directory / "function.tcl"
            script.write_text(self._macro(directory, record, "", compiled_script=compiled["script"]), encoding="ascii")
            record["macro_sha256"] = hashlib.sha256(script.read_bytes()).hexdigest()
            write_json(directory / "command.json", record)
            thread = threading.Thread(target=self._run, args=(directory, record, script), daemon=True,
                                      name="surpac-scl-" + command_id)
            self._threads[(session_id, command_id)] = thread
            thread.start()
            return record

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
        form_definitions, form_fingerprints = declared_forms(functions, scripts.parent / "forms")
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
                or BLOCKED.search(function_name) or re.search(r'\.(?:TCL|TBC|PY|PS1|BAT|CMD|EXE|DLL)\b', function_name)):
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
        catalogue, sha, metadata = self._catalogue()
        if expected_catalog_sha256 is not None and expected_catalog_sha256 != sha:
            raise ValueError("Native catalogue changed; restart discovery from the first page")
        command_evidence = None
        if command_source is not None:
            command_evidence = self._documented_command(catalogue, query, command_source)
        words = query.upper().split()
        matches = [dict(function_name=fn, forms=forms, open_supported=not bool(BLOCKED.search(fn)),
                        aliases=metadata["aliases"].get(fn, [])[:12],
                        aliases_truncated=len(metadata["aliases"].get(fn, [])) > 12,
                        ui_sources=metadata["ui_sources"].get(fn, [])[:8],
                        ui_sources_truncated=len(metadata["ui_sources"].get(fn, [])) > 8,
                        invocation="INTERACTIVE_KNOWN_FORMS" if forms else "NATIVE_DEFAULT_UI",
                        requires_copied_database_context=bool(DATABASE_FUNCTION.search(fn)),
                        status="DISCOVERED_METADATA_NOT_EXECUTION_VERIFIED")
                   for fn, forms in catalogue.items()
                   if all(word in (fn + " " + " ".join(metadata["aliases"].get(fn, []))).upper() for word in words)]
        page = matches[offset:offset + limit]
        for entry in page:
            if command_evidence and entry['function_name'] == query:
                entry.update(command_source=command_source, command_evidence=command_evidence)
            entry["form_definitions"] = {form: metadata["form_definitions"][form] for form in entry["forms"]
                                         if form in metadata["form_definitions"]}
            entry["parameter_schema"] = declared_specs(entry["forms"], metadata["form_definitions"])
        if parameter_source is not None:
            matches = [entry for entry in matches if query.strip().upper() == entry["function_name"]]
            if len(matches) != 1:
                raise ValueError("First find the exact canonical function name, then query it with parameter_source")
            page = matches[offset:offset + limit]
            specs, source = load_parameter_specs(self.root, matches[0]["function_name"], parameter_source,
                                                library=self.help_library)
            for entry in page:
                entry.update(parameter_schema=declared_specs(entry["forms"], metadata["form_definitions"], specs),
                             parameter_source=parameter_source, parameter_evidence=source,
                             form_definitions={form: metadata["form_definitions"][form] for form in entry["forms"]
                                               if form in metadata["form_definitions"]})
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
            if path.suffix.lower() not in {".str", ".dtm", ".mdl", ".ddb", ".mdb", ".csv", ".not", ".txt", ".pdf", ".dwf", ".dxf", ".stl", ".png"} or not path.is_file():
                continue
            if not path.resolve().is_relative_to(base):
                raise ValueError("Native output file is redirected outside the working copy")
            digest = hashlib.sha256()
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
            found[path.name] = dict(artifact=path.relative_to(self.root).as_posix(), bytes=path.stat().st_size, sha256=digest.hexdigest())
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
            record["file_observation_boundary"] = "First post-return observation of top-level STR/DTM/CSV/DWF/DXF/STL/PNG in the owned copy; file changes are not independent causal/geological proof, and nested exports are not inventoried"

    def _reconcile(self, directory, record):
        if record["state"] == "REJECTED_BEFORE_NATIVE" and record.get("native_submitted") is False:
            return record
        macro = directory / "function.tcl"
        if not macro.resolve().is_relative_to(directory.resolve()) or hashlib.sha256(macro.read_bytes()).hexdigest() != record["macro_sha256"]:
            raise ValueError("Native function source changed; preserve the command and do not trust or replay it")
        result = result_for(directory, record)
        if result is not None:
            record.update(result)
            self._capture_files(record)
            record['next_action'] = ('The native function has returned. Observe the final idle UI, then call surpac_controls_end '
                                     'with this session_id and the returned observation_id. After ENDED, read native objects/artifacts, '
                                     'save and reopen. A native return0 alone does not verify the requested result.')
        elif record["state"] not in TERMINAL:
            expected = record["identity"]
            actual = _process_identity(expected["pid"])
            if not actual or actual[0] != expected["pid"] or actual[1] != expected["start_time"] or os.path.normcase(os.path.realpath(actual[2])) != os.path.normcase(os.path.realpath(expected["executable"])):
                record.update(state="IDENTITY_NOT_VERIFIED_PARTIAL_PRESERVED", next_action="Process identity is no longer verified. Preserve partial outputs and do not replay this command.")
            elif not self._threads.get((record["session_id"], record["command_id"])) or not self._threads[(record["session_id"], record["command_id"])].is_alive():
                record.update(state="UNKNOWN", next_action="The original request may have effects. Observe the same owned session; do not resend or release its pending function lease.")
        write_json(directory / "command.json", record)
        return record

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
                                                library=self.help_library)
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
        database_context = None
        if DATABASE_FUNCTION.search(function_name):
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
                        intent=intent, state="REJECTED_BEFORE_NATIVE", native_submitted=False,
                        error=str(error), physical_input_sent=False, input_desktop_switch_sent=False,
                        next_action="The native function was NOT submitted. Observe idle UI and end this control lease, read the current target, then plan a new command ID. Reconcile this ID without replay.")
                    write_json(directory / "command.json", rejected)
                    return rejected
            record = dict(schema="surpac-native-function/v1", session_id=session_id, command_id=command_id,
                          function_name=function_name, catalog_sha256=sha, intent=intent, identity=binding["identity"],
                          catalog_sources=metadata["sources"],
                          parameter_source=parameter_source, parameter_evidence=source,
                          command_source=command_source, command_evidence=command_evidence,
                          parameter_schema=specs, execution_mode=mode,
                          graphics_inputs=list(graphics.groups), resolved_graphics_targets=resolved_graphics,
                          native_submitted=True,
                          copied_database_context=database_context,
                          owned_cwd=binding["cwd"],
                          before_files=self._files(binding["cwd"]),
                          state="SUBMITTED", executor_pid=os.getpid(),
                          next_action="Use controls_observe and the actual form fields. After Apply/Cancel, get this same command, then observe idle and end controls. Native return is not output/geological validation.",
                          physical_input_sent=False, input_desktop_switch_sent=False)
            script = directory / "function.tcl"
            script.write_text(self._macro(directory, record, body), encoding="ascii")
            record["macro_sha256"] = hashlib.sha256(script.read_bytes()).hexdigest()
            write_json(directory / "command.json", record)
            thread = threading.Thread(target=self._run, args=(directory, record, script), daemon=True,
                                      name="surpac-function-" + command_id)
            self._threads[(session_id, command_id)] = thread
            thread.start()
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
        cleanup = ("\ncatch {namespace delete " + record["native_namespace"] + "}\n"
                   if compiled_script is not None else "\n")
        return ("namespace eval " + ns + " {\nset expected_cwd " + literal(Path(record["owned_cwd"]).as_posix()) +
                "\nif {![string equal -nocase [file normalize [pwd]] [file normalize $expected_cwd]]} {error {Owned native working directory changed; reconcile before opening a function}}\n" +
                "set fn " + literal(record["function_name"]) + "\nset body " + literal(body) +
                "\nset code [catch {" + native_call + "} value]" + cleanup + "binary scan [encoding convertto utf-8 $value] H* result_hex\n" +
                "set result [format {" + template + "} $code $result_hex]\nset path " + path +
                "\nset tmp [file join [file dirname $path] .fn-[pid].tmp]\nset f [open $tmp {WRONLY CREAT EXCL}]\n" +
                "fconfigure $f -encoding utf-8 -translation lf\nputs -nonewline $f $result\nclose $f\nfile rename -force $tmp $path\n}\nnamespace delete " + ns + "\n")

    def _run(self, directory, record, script):
        error = None
        try:
            self.client_factory(SessionIdentity(**record["identity"])).request("source " + literal(script.as_posix()))
        except Exception as exception:
            error = str(exception)
        try:
            with self.controls._serial(record["session_id"]):
                current = json.loads((directory / "command.json").read_text(encoding="utf8"))
                try:
                    result = result_for(directory, current)
                except Exception as exception:
                    result, error = None, str(exception)
                if result is not None:
                    current.update(result)
                    self._capture_files(current)
                else:
                    current.update(state="UNKNOWN", error=error or "Native request returned without its independent receipt",
                                   next_action="Do not replay. Observe the same owned session and reconcile this original function command.")
                write_json(directory / "command.json", current)
        except ValueError as exception:
            if not str(exception).startswith('CONTROL_CHANNEL_BUSY:'):
                raise
            # Native execution already returned. Its independent receipt remains
            # immutable; get() reconciles it when the observation channel is free.
