"""Bounded literal SclFunction parameters; this module does not execute scripts."""
import math
import re

_KEY = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
_FILE_FIELD = re.compile(r"(?:location|path|file|fname|file_name|filename|directory|loc)$", re.I)
_RANGE_NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"


def literal_range(value):
    """Installed Ranges help: one number, start/end/step, ; unions or @basename.

    Semicolons are data only in this declared field format. No Tcl expression,
    quote, substitution or control character is admitted into the quoted value.
    The native reader retains responsibility for range ordering/expansion.
    """
    if type(value) not in (str, int, float):
        raise ValueError("A range needs literal numeric syntax or @rangefile")
    text = str(value)
    if len(text) > 128 or any(ord(c) < 32 for c in text):
        raise ValueError("A native range field accepts at most128 literal characters")
    if not text:
        return text
    for part in text.split(";"):
        part = part.strip()
        if part.startswith("@"):
            name = part[1:]
            if not name or name in {".", ".."} or not re.fullmatch(r"[\w.-]+", name):
                raise ValueError("Use @rangefile in the native working directory")
            continue
        values = [item.strip() for item in part.split(",")]
        if not 1 <= len(values) <= 3 or any(not re.fullmatch(_RANGE_NUMBER, item) for item in values):
            raise ValueError("Use n, start,end[,step] or semicolon-separated native ranges")
        numbers = [float(item) for item in values]
        if any(not math.isfinite(item) for item in numbers) or len(numbers) == 3 and numbers[2] == 0:
            raise ValueError("Range values must be finite and its step nonzero")
    return text


def validate_declared_scalar(value, definition):
    """Check literal vendor choices and numeric bounds before native side effects."""
    if definition.get("kind") == "checkbox":
        # Legacy forms use Y/N; other shipped forms explicitly use Yes/No
        # or lower-case values. Send the declared machine token, not 0/1.
        selected = definition.get("selected_value") or "Y"
        unselected = definition.get("unselected_value") or "N"
        if type(value) is str and value in (selected, unselected):
            text = value
        elif type(value) is bool:
            text = selected if value else unselected
        elif type(value) in (str, int) and str(value).lower() in {"0", "1", "true", "false", "y", "n"}:
            text = selected if str(value).lower() in {"1", "true", "y"} else unselected
        else:
            raise ValueError("A declared checkbox needs a boolean, 0/1, true/false or Y/N")
        text = literal_scalar(text)
    elif definition.get("format") == "range":
        text = literal_range(value)
    else:
        text = literal_scalar(value)
    choices = definition.get("values")
    if choices and not (text == "" and definition.get("null") is True) and text not in [str(item) for item in choices]:
        raise ValueError("Value does not match the installed form's declared machine choices")
    # decimal_angle bounds in Guido resources may be radians while the form
    # accepts degrees. Do not apply those bounds without a unit contract.
    numeric_format = definition.get("format")
    if numeric_format in {"integer", "double", "float"} and text:
        if numeric_format == "integer" and not re.fullmatch(r"[+-]?\d+", text):
            raise ValueError("A declared integer field needs an integer")
        try:
            number = float(text)
        except ValueError as exc:
            if (definition.get("numeric_or_attribute") is True
                    and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,31}", text)):
                maximum = definition.get("max_length")
                if type(maximum) is int and len(text) > maximum:
                    raise ValueError("Value exceeds the installed form's declared length")
                return text
            raise ValueError("A declared numeric field needs a finite number") from exc
        if not math.isfinite(number):
            raise ValueError("A declared numeric field needs a finite number")
        for bound, lower in ((definition.get("low_bound"), True), (definition.get("high_bound"), False)):
            if type(bound) in (int, float) and ((number < bound) if lower else (number > bound)):
                raise ValueError("Number is outside the installed form's declared bounds")
    maximum = definition.get("max_length")
    # Combo editor width/length can be shorter than its declared machine
    # choices (MultiBenchDesign uses max_length2 and "by height"). Exact
    # declared values are authoritative; arbitrary text still obeys its bound.
    if not choices and type(maximum) is int and len(text) > maximum:
        raise ValueError("Value exceeds the installed form's declared length")
    return text


def literal_scalar(value):
    if type(value) not in (str, int, float) or isinstance(value, float) and not math.isfinite(value):
        raise ValueError("Native form values must be finite numbers or literal strings")
    text = str(value)
    if len(text) > 1023 or any(char in text for char in '\\"{}[];$') or any(ord(char) < 32 for char in text):
        raise ValueError("Use simple literal form values and forward-slash paths; no code or control characters")
    return text


def render_body(known_forms, forms=None, parameters=None, parameter_specs=None, mode="interactive", *, finite_graphics=False):
    if mode not in ("interactive", "apply"):
        raise ValueError("Use interactive or apply mode")
    supplied = {} if forms is None else forms
    top = {} if parameters is None else parameters
    specs = parameter_specs or {"parameters": {}, "forms": {}}
    if not isinstance(supplied, dict) or not isinstance(top, dict):
        raise ValueError("Provide form/parameter maps, not script text")
    documented_forms = specs.get("forms", {})
    if set(supplied) - (set(known_forms) | set(documented_forms)):
        raise ValueError("Use form IDs discovered for this native function or exact official example")
    count, cells = 0, 0

    def field(name, value, definition):
        nonlocal cells
        if not isinstance(name, str) or not _KEY.fullmatch(name):
            raise ValueError("Use literal parameter identifiers; reserved fields are managed by mode")
        if isinstance(definition, dict) and definition.get("kind") == "scalar":
            try:
                rendered = validate_declared_scalar(value, definition["metadata"])
            except ValueError as error:
                raise ValueError("Invalid field " + name + ": " + str(error)) from error
            return name + '=\"' + rendered + '\"'
        if isinstance(definition, dict) and "record_fields" in definition:
            if not isinstance(value, dict) or set(value) != {"records"}:
                raise ValueError("A documented nested record group needs exactly records")
            records = value["records"]
            if not isinstance(records, list) or len(records) > 10000:
                raise ValueError("A native record group accepts at most10000 rows")
            declared, rendered = definition["record_fields"], []
            file_fields = {key for key in declared if _FILE_FIELD.search(key)}
            if mode == "apply" and file_fields and not records:
                raise ValueError("Supply explicit file-location records before automatic apply")
            for row in records:
                if not isinstance(row, dict) or len(row) > 100 or set(row) - declared.keys():
                    raise ValueError("Nested record fields must match the pinned official definition")
                if mode == "apply" and file_fields - row.keys():
                    raise ValueError("Supply explicit file-location fields in every automatic record")
                cells += len(row)
                if cells > 100000:
                    raise ValueError("Split native table/record input above100000 cells")
                values = (['_action="' + ("apply" if mode == "apply" else "display") + '"']
                          if definition.get("record_action") is True else [])
                for key, item in sorted(row.items()):
                    if not _KEY.fullmatch(key):
                        raise ValueError("Reserved or invalid nested record field")
                    if item is None:
                        if mode == "apply" and key in file_fields:
                            raise ValueError("Automatic record file-location fields cannot be null")
                        if declared[key] != "nullable_scalar":
                            raise ValueError("Null was not declared for this nested record field")
                        values.append(key + "=null")
                    else:
                        metadata = definition.get("record_definitions", {}).get(key)
                        rendered_value = (validate_declared_scalar(item, metadata)
                                          if metadata is not None else literal_scalar(item))
                        values.append(key + '=\"' + rendered_value + '\"')
                rendered.append("{" + " ".join(values) + "}")
            return name + "={" + " ".join(rendered) + "}"
        if isinstance(definition, dict) and "columns" in definition:
            if not isinstance(value, dict) or set(value) != {"columns", "rows"}:
                raise ValueError("A documented table needs exactly columns and rows")
            columns, rows = value["columns"], value["rows"]
            if (not isinstance(columns, list) or not 1 <= len(columns) <= 64
                    or any(not isinstance(column, str) or not _KEY.fullmatch(column) for column in columns)
                    or len(set(columns)) != len(columns)
                    or columns not in [definition.get("columns"), *definition.get("alternative_columns", [])]):
                raise ValueError("Table columns/order must match the pinned official definition")
            if not isinstance(rows, list) or len(rows) > 10000:
                raise ValueError("A native table accepts at most10000 explicit rows")
            rendered = []
            for row in rows:
                if not isinstance(row, list) or len(row) != len(columns):
                    raise ValueError("Each native table row must match the exact column count")
                cells += len(row)
                if cells > 100000:
                    raise ValueError("Split native table input above100000 cells into separate tasks")
                column_defs = definition.get("column_definitions", {})
                values = []
                for column, item in zip(columns, row):
                    column_def = column_defs.get(column, {})
                    if item is None:
                        if column not in definition.get("nullable_columns", []) and column_def.get("null") is not True:
                            raise ValueError("Null was not declared for this native table column: " + column)
                        values.append("null")
                    else:
                        values.append('"' + validate_declared_scalar(item, column_def) + '"')
                rendered.append("{" + " ".join(values) + "}")
            return name + "=table {" + " ".join(columns) + "} {" + " ".join(rendered) + "}"
        if definition != "scalar":
            raise ValueError("Parameter is not declared by this function's installed metadata/help")
        return name + '="' + literal_scalar(value) + '"'

    def fields(values, definitions, automatic=False):
        if not isinstance(values, dict) or len(values) > 100:
            raise ValueError("Provide at most100 literal fields per native form")
        if automatic:
            def active(key, trail=()):
                if key in trail:
                    return None
                definition = definitions.get(key)
                metadata = definition.get("metadata", {}) if isinstance(definition, dict) else {}
                conditions = metadata.get("active_when", [])
                states = []
                for condition in conditions:
                    if not isinstance(condition, dict):
                        return None
                    controller = condition["field"]
                    declared = definitions.get(controller)
                    if (controller not in values or not isinstance(declared, dict)
                            or declared.get("kind") != "scalar"
                            or active(controller, (*trail, key)) is not True):
                        return None
                    current = validate_declared_scalar(values[controller], declared["metadata"])
                    equal = current == condition["value"]
                    states.append(equal if condition["operator"] == "==" else not equal)
                return all(states)

            required = set()
            for key, definition in definitions.items():
                if active(key) is False:
                    continue
                if (_FILE_FIELD.search(key.rsplit(".", 1)[-1]) or isinstance(definition, dict)
                        and definition.get("metadata", {}).get("kind") == "file"):
                    required.add(key.split(".", 1)[0])
                if isinstance(definition, dict) and (any(_FILE_FIELD.search(column) for column in definition.get("columns", []))
                        or any(value.get("kind") == "file" for value in definition.get("column_definitions", {}).values())):
                    required.add(key)
            if required - values.keys():
                raise ValueError("Supply explicit file-location fields before automatic apply, or inspect defaults in interactive mode: "
                                 + ", ".join(sorted(required - values.keys())))
        return [field(key, value, definitions.get(key)) for key, value in sorted(values.items())]

    # Installed metadata may list only the first form of a function. Native
    # SclFunction otherwise auto-applies an unlisted later form and cancels on
    # missing values. Keep unknown forms observable; explicit supplied forms
    # below retain their own apply/display action.
    root_action = "apply" if top and mode == "apply" else "display"
    # Row-local actions and explicit terminal cancellation are compiled in the
    # graphical tables. Leave root action unset so data rows apply, while an
    # unknown ordinary form can display instead of silently cancelling.
    lines = (['_missing="display"', '_error="display"'] if finite_graphics else
             ['_action="' + root_action + '"', '_error="display"', '_missing="display"'])
    if top:
        lines.extend(fields(top, specs.get("parameters", {}), mode == "apply"))
    order = list(known_forms) + [key for key in supplied if key not in known_forms]
    for form in order:
        if not isinstance(form, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,79}", form):
            raise ValueError("Use exact installed form IDs")
        value = supplied.get(form, {})
        instances = value if isinstance(value, list) else [value]
        if not instances:
            raise ValueError("An explicit repeating form must contain at least one instance")
        count += len(instances)
        if count > 100:
            raise ValueError("Split input above100 native form instances")
        definitions = {key: "scalar" for key in known_forms.get(form, [])}
        definitions.update(documented_forms.get(form, {}))
        rendered = []
        for instance in instances:
            action = "apply" if mode == "apply" and form in supplied else "display"
            parts = ['_action="' + action + '"', '_error="display"', '_missing="display"']
            parts.extend(fields(instance, definitions, action == "apply"))
            rendered.append("{" + " ".join(parts) + "}")
        lines.append(form + "={" + " ".join(rendered) + "}")
    result = "\n".join(lines)
    if len(result.encode("utf8")) > 2 * 1024 * 1024:
        raise ValueError("Split native arguments above2MiB into bounded tasks")
    return result
