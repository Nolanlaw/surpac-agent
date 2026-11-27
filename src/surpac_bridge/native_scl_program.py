"""Compile documented SCL calls from JSON data; caller script text is never evaluated."""
from __future__ import annotations

import math
from pathlib import Path
import re

ID = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,31}")
TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,79}")
SCL = re.compile(r"[sS]cl[A-Za-z0-9_]+")
# SclCreateGuidoForm sources its definition and executes an initialization
# body. Its arguments are Tcl code, even when encoded as literal strings.
# Existing native forms use function_open/semantic controls instead.
DENIED = re.compile(
    r"(?i)^scl(?:CreateGuidoForm|Function|Macro|Eval|Exec|Shell|Run|Source|"
    r"System(?:Option|Command)|(?:Set|Change)(?:CurrentDir|WorkingDir|Directory|Logical|Environment|"
    r"Option|Preference|Profile|Config|Default|Registry|System)|LoadProfile|"
    r"Licence|License|Install|Config|Default|Exit|Quit|Select|Drag)"
)
DATABASE = re.compile(r"(?i)^scl(?:Databases|OpenDatabase|CloseDatabase|Query|Insert|Update|Delete|Constraint|Process|GetIterator)")
FILE_OR_CONNECTION_API = re.compile(
    r"(?i)open|save|import|export|database|connect|attach|recall|(?:read|write|load).*(?:file|model|raster)|"
    r"(?:file|model|raster).*(?:read|write|load)"
)
TEXT_RESULT = re.compile(r"(?i)^(?:scl)?(?:getid|getname|getvalue(?:byname)?|getfilename|getpath|countitems)$")
HANDLE_PATTERN = r"^::[A-Za-z][A-Za-z0-9_]*(::[A-Za-z][A-Za-z0-9_]*)+[.][0-9]+$"


def tcl_literal(value):
    return "[encoding convertfrom utf-8 [binary format H* {" + value.encode("utf8").hex() + "}]]"


def _identifier(value):
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise ValueError("Use a short ASCII step/alias identifier")
    return value


def compile_program(program, sources, cwd, namespace):
    """Return trusted Tcl built from documented names, encoded literals and refs.

    Source bytes/citations are validated by the owning service. The compiler
    accepts only its numbered SCL help scope and proves name admission; argument
    semantics and requested results must still be checked against real Surpac.
    """
    if not isinstance(namespace, str) or not re.fullmatch(r"::surpac_scl_[0-9a-f]{20}", namespace):
        raise ValueError("Use the process-bound native SCL namespace")
    cwd = Path(cwd).resolve()
    if not isinstance(sources, list) or not 1 <= len(sources) <= 20:
        raise ValueError("Supply1..20 exact installed SCL help sources")
    text = []
    for source in sources:
        if (not isinstance(source, dict) or set(source) != {"document_id", "source_sha256", "text"}
                or not re.fullmatch(r"Content/Surpac/scl/[A-Za-z0-9_/.-]+\.htm", source["document_id"])
                or ".." in source["document_id"].split("/")
                or not re.fullmatch(r"[0-9a-f]{64}", source["source_sha256"])):
            raise ValueError("Only exact installed SCL help citations admit API names")
        if not isinstance(source["text"], str) or len(source["text"].encode("utf8")) > 2 * 1024**2:
            raise ValueError("Select a bounded installed SCL help document")
        text.append(source["text"])
    documented = "\n".join(text)
    if not isinstance(program, list) or not 1 <= len(program) <= 100:
        raise ValueError("A native SCL program has1..100 explicit calls")
    ids, called, binding_count, literal_bytes = set(), [], 0, 0
    known_aliases, text_aliases = set(), set()
    database_opens = []

    def name(token, scl=True):
        if (not isinstance(token, str) or not (SCL if scl else TOKEN).fullmatch(token)
                or DENIED.search(token) or not re.search(r"\b" + re.escape(token) + r"\b", documented)):
            raise ValueError("API name is undocumented or belongs to a script/global/interactive route: " + str(token))
        called.append(token)
        return token

    def scalar(value, *, text_only=False):
        nonlocal literal_bytes
        if isinstance(value, list):
            raise ValueError("Lists require the explicit literal wrapper")
        if value is None:
            value = ""
        elif type(value) is bool:
            value = "1" if value else "0"
        elif type(value) in (int, float):
            if (type(value) is float and not math.isfinite(value)) or (type(value) is int and value.bit_length() > 1024):
                raise ValueError("Native API numbers must be finite")
            value = str(value)
        elif not isinstance(value, str):
            raise ValueError("Use literal JSON scalars, lists, or explicit refs/out/var")
        if "\x00" in value:
            raise ValueError("NUL is not a supported native text value")
        literal_bytes += len(value.encode("utf8"))
        if literal_bytes > 100000:
            raise ValueError("Split literal input above100000 bytes")
        normalized = value.replace("\\", "/")
        if not text_only and (re.search(r"(?i)(?:https?://|\b(?:dsn|server|provider)\s*=)", normalized)
                or normalized.startswith("//") or ".." in normalized.split("/")
                or re.search(r"(?:^|[\s\"'(])\.\./", normalized)):
            raise ValueError("Native API data may not introduce external connections or path traversal")
        absolute = re.search(r"(?:[A-Za-z]:/|(?<![/\w])/[/\w])", normalized)
        if absolute and not text_only:
            candidate = Path(normalized)
            if not candidate.is_absolute() or not candidate.resolve().is_relative_to(cwd):
                raise ValueError("Native API file paths must remain inside this owned work copy")
        return tcl_literal(value)

    def literal(value, depth=0, *, text_only=False):
        if depth > 12:
            raise ValueError("Literal list nesting exceeds12")
        if isinstance(value, list):
            if len(value) > 10000:
                raise ValueError("Split large native lists")
            return "[list " + " ".join(literal(v, depth + 1, text_only=text_only) for v in value) + "]"
        return scalar(value, text_only=text_only)

    lines = ["namespace eval " + namespace + " {", "variable handles", "variable remaining 8192", "set remaining 8192",
        "array unset handles; array set handles {}",
        # Hex fields avoid interpreting native output as JSON/Tcl source. The
        # whole program has a fixed shared byte budget and explicit truncation.
        'proc _encode {value} {variable remaining; binary scan [encoding convertto utf-8 $value] H* hex; set truncated false; if {[string length $hex] > $remaining} {if {$remaining <= 0} {set hex {}} else {set hex [string range $hex 0 [expr {$remaining-1}]]}; set truncated true}; incr remaining -[string length $hex]; return [format {{"value_utf8_hex":"%s","truncated":%s}} $hex $truncated]}',
        "set _steps {}; set _failed 0"]
    for step_no, step in enumerate(program):
        if (not isinstance(step, dict) or set(step) - {"id", "command", "receiver", "method", "args", "store_result", "expect"}
                or "id" not in step or ("command" in step) == ("receiver" in step)):
            raise ValueError("Each step needs id and exactly one command/receiver")
        step_id = _identifier(step["id"])
        if step_id in ids:
            raise ValueError("Native step IDs must be unique")
        ids.add(step_id)
        args = step.get("args", [])
        if not isinstance(args, list) or len(args) > 32:
            raise ValueError("Provide at most32 explicit native arguments per call")
        database_open = None
        if str(step.get("command", step.get("method", ""))).casefold() == "sclopendatabase":
            if "command" not in step:
                raise ValueError("Use the guarded SclOpenDatabase command with a staged definition")
            if (len(args) not in (2, 3) or not isinstance(args[0], dict) or set(args[0]) != {"out"}):
                raise ValueError("SclOpenDatabase requires a new output alias and an explicit local definition file")
            filename = args[1]
            if isinstance(filename, dict) and set(filename) == {"literal"}:
                filename = filename["literal"]
            if not isinstance(filename, str) or not filename or Path(filename).suffix.lower() not in {".ddb", ".sdb"}:
                raise ValueError("SclOpenDatabase needs a literal local DDB/SDB filename")
            if len(args) == 3 and (not isinstance(args[2], str) or args[2] not in {
                    "GeologyDatabase", "SurveyDatabase", "SchedulingDatabase", "SurplanDatabase"}):
                raise ValueError("Use a documented literal SCL database type")
            target = (cwd / filename).resolve()
            if not target.is_relative_to(cwd):
                raise ValueError("Native database definitions must remain inside the owned work copy")
            database_open = dict(step_id=step_id, database_definition=str(target),
                expected_database_id=target.stem, requires_no_connected_database=True)
            database_opens.append(database_open)
        setup, operands, outputs, new_aliases = [], [], [], set()
        if "command" in step:
            api = name(step["command"])
            operands.append(tcl_literal(api))
            if "method" in step:
                raise ValueError("A top-level command has no receiver method")
        else:
            receiver = step["receiver"]
            if isinstance(receiver, dict) and set(receiver) == {"ref"}:
                alias = _identifier(receiver["ref"])
                if alias not in known_aliases:
                    raise ValueError("Receiver refs are scoped to earlier outputs in this SAME program; resolve the object afresh")
                setup.extend(['if {![info exists handles(' + alias + ')]} {error {Native receiver alias is absent}}',
                    'if {![regexp {' + HANDLE_PATTERN + '} $handles(' + alias + ')]} {error {Receiver is not a Surpac object handle}}'])
                operands.append("$handles(" + alias + ")")
                method = name(step.get("method"))
            elif isinstance(receiver, str):
                name(receiver)
                method = name(step.get("method"), scl=False)
                if not re.search(r"\b" + re.escape(receiver) + r"\s+" + re.escape(method) + r"\b", documented):
                    raise ValueError("The exact native class/method pair is not documented by these sources")
                operands.append(tcl_literal(receiver))
            else:
                raise ValueError("Use a documented native class or a stored native receiver ref")
            api = method
            operands.append(tcl_literal(api))
        sensitive = bool(FILE_OR_CONNECTION_API.search(api) or DATABASE.match(api))
        for index, arg in enumerate(args):
            # Description fields are native data, not file/connection operands.
            # Keep NUL/budget/literal encoding checks, but do not misclassify
            # geological notes such as "Ratio 1 /2" or a provenance URL as paths.
            text_only = (step.get('method') == 'SclSetValueByName' and index == 1
                         and isinstance(args[0], str)
                         and (args[0] == 'desc' or re.fullmatch(r'd(?:[1-9]|[1-9][0-9]|100)', args[0])))
            if not isinstance(arg, dict):
                operands.append(scalar(arg, text_only=text_only))
                continue
            if len(arg) != 1:
                raise ValueError("Arguments use exactly one literal/ref/out/var key")
            kind, value = next(iter(arg.items()))
            if kind == "literal":
                operands.append(literal(value, text_only=text_only))
            elif kind in {"ref", "out", "var"}:
                alias = _identifier(value)
                if sensitive and kind in {"ref", "var"}:
                    if alias not in known_aliases or alias in text_aliases:
                        raise ValueError("File and database parameters require checked literals or native object handles")
                    handle = "$handles(" + alias + ")"
                    setup.append('if {![info exists handles(' + alias + ')] || ![regexp {' + HANDLE_PATTERN + '} '
                        + handle + '] || [namespace which -command ' + handle
                        + '] ne ' + handle + '} {error {File and database calls cannot use an unchecked text reference}}')
                if kind == "ref":
                    if alias not in known_aliases:
                        raise ValueError("Argument refs require an earlier output in this program")
                    setup.append('if {![info exists handles(' + alias + ')]} {error {Native argument alias is absent}}')
                    operands.append("$handles(" + alias + ")")
                else:
                    variable = "v_" + str(step_no) + "_" + str(index)
                    if kind == "out":
                        if alias in known_aliases or alias in new_aliases:
                            raise ValueError("Output aliases must be new and unique")
                        new_aliases.add(alias)
                        setup.append('if {[info exists handles(' + alias + ')]} {error {Choose a new output alias}}')
                        setup.append("unset -nocomplain " + variable)
                    else:
                        if alias not in known_aliases:
                            raise ValueError("A by-reference var requires an earlier output in this program")
                        setup.append('if {![info exists handles(' + alias + ')]} {error {Native var alias is absent}}')
                        setup.append("set " + variable + " $handles(" + alias + ")")
                    operands.append(tcl_literal(namespace + "::" + variable))
                    outputs.append((alias, variable))
                    binding_count += 1
            else:
                raise ValueError("Unknown native argument kind")
        result_alias = step.get("store_result")
        if result_alias is not None:
            result_alias = _identifier(result_alias)
            if result_alias in known_aliases or result_alias in new_aliases:
                raise ValueError("Result aliases must be new and unique")
            new_aliases.add(result_alias)
            if TEXT_RESULT.fullmatch(api):
                text_aliases.add(result_alias)
            setup.append('if {[info exists handles(' + result_alias + ')]} {error {Choose a new result alias}}')
            binding_count += 1
        if binding_count > 64:
            raise ValueError("Split native programs above64 output bindings")
        if database_open:
            # Native2020 can reuse an already connected database despite a
            # different filename argument. Refuse before the open, then assert
            # the returned object's actual identity before any later API call.
            setup.append('if {[sclDatabases SclCountItems] != 0} {error {A database is already connected; inspect and close the owned connection before opening another database}}')
        invocation = ["set _cmd [list " + " ".join(operands) + "]", "set _invoked true", "set _native_value [{*}$_cmd]"]
        if database_open:
            variable = outputs[0][1]
            invocation.extend([
                'if {![info exists ' + variable + ']} {error {Opened database handle is absent}}',
                'if {![regexp {' + HANDLE_PATTERN + '} [set ' + variable + ']]} {error {Opened database is not a native object handle}}',
                'set _opened_database_id [[set ' + variable + '] SclGetId]',
                'if {![string equal -nocase $_opened_database_id ' + tcl_literal(database_open['expected_database_id']) + ']} {error [list {Opened database identity differs from the selected work copy} $_opened_database_id]}'])
        if "expect" in step:
            expected = scalar(step["expect"])
            invocation.append("if {![string equal $_native_value " + expected + "]} {error [list {Native return differs from expected value} $_native_value]}")
        invocation.append("set _native_value")
        lines.extend(["if {!$_failed} {", "set _invoked false"] +
                     ["unset -nocomplain " + variable for _, variable in outputs] + ["set _rc [catch {"] + setup +
                     invocation + ["} _value]", "set _outputs {}"])
        if result_alias:
            lines.append("if {!$_rc} {set handles(" + result_alias + ") $_value}")
            lines.append('if {!$_rc} {lappend _outputs [format {{"alias":"' + result_alias + '","value":%s}} [_encode $_value]]}')
        for alias, variable in outputs:
            lines.extend(["if {$_invoked} {", "if {[info exists " + variable + "]} {", "set handles(" + alias + ") [set " + variable + "]",
                'lappend _outputs [format {{"alias":"' + alias + '","value":%s}} [_encode [set ' + variable + ']]]',
                "} else {unset -nocomplain handles(" + alias + ")}", "}"])
        lines.extend(['lappend _steps [format {{"id":"' + step_id + '","native_invoked":%s,"catch_code":%d,"result":%s,"outputs":[%s]}} $_invoked $_rc [_encode $_value] [join $_outputs ,]]',
                      "if {$_rc} {set _failed 1}", "}"])
        known_aliases.update(new_aliases)
    lines.extend(['set _status [expr {$_failed ? "API_ERROR" : "SUCCEEDED"}]',
                  'format {{"program_state":"%s","steps":[%s]}} $_status [join $_steps ,]', "}"])
    script = "\n".join(lines)
    if len(script.encode("ascii")) > 2 * 1024**2:
        raise ValueError("Split compiled native API input above2MiB")
    return dict(script=script, namespace=namespace, called_names=list(dict.fromkeys(called)),
                requires_database=any(DATABASE.search(token) for token in called), database_open_guards=database_opens)
