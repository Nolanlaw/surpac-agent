"""Bounded literal SclFunction parameters; this module does not execute scripts."""
import math
import re

_KEY = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
_FILE_FIELD = re.compile(r"(?:location|path|file|fname|file_name|filename|directory|loc)$", re.I)


def validate_declared_scalar(value, definition):
    """Check literal vendor choices and numeric bounds before native side effects."""
    text = literal_scalar(value)
    choices = definition.get("values")
    if choices and text not in [str(item) for item in choices]:
        raise ValueError("Value does not match the installed form's declared machine choices")
    if definition.get("kind") == "checkbox" and text.lower() not in {"0", "1", "true", "false"}:
        raise ValueError("A declared checkbox needs0/1 or true/false")
    # decimal_angle bounds in Guido resources may be radians while the form
    # accepts degrees. Do not apply those bounds without a unit contract.
    numeric_format = definition.get("format")
    if numeric_format in {"integer", "double", "float"} and text:
        if numeric_format == "integer" and not re.fullmatch(r"[+-]?\d+", text):
            raise ValueError("A declared integer field needs an integer")
        try:
            number = float(text)
        except ValueError as exc:
            raise ValueError("A declared numeric field needs a finite number") from exc
        if not math.isfinite(number):
            raise ValueError("A declared numeric field needs a finite number")
        for bound, lower in ((definition.get("low_bound"), True), (definition.get("high_bound"), False)):
            if type(bound) in (int, float) and ((number < bound) if lower else (number > bound)):
                raise ValueError("Number is outside the installed form's declared bounds")
    maximum = definition.get("max_length")
    if type(maximum) is int and len(text) > maximum:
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
            return name + '=\"' + validate_declared_scalar(value, definition["metadata"]) + '\"'
        if isinstance(definition, dict) and "columns" in definition:
            if not isinstance(value, dict) or set(value) != {"columns", "rows"}:
                raise ValueError("A documented table needs exactly columns and rows")
            columns, rows = value["columns"], value["rows"]
            if (not isinstance(columns, list) or not 1 <= len(columns) <= 64
                    or any(not isinstance(column, str) or not _KEY.fullmatch(column) for column in columns)
                    or len(set(columns)) != len(columns) or columns != definition.get("columns")):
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
                rendered.append("{" + " ".join('"' + validate_declared_scalar(item, column_defs.get(column, {})) + '"'
                                                for column, item in zip(columns, row)) + "}")
            return name + "=table {" + " ".join(columns) + "} {" + " ".join(rendered) + "}"
        if definition != "scalar":
            raise ValueError("Parameter is not declared by this function's installed metadata/help")
        return name + '="' + literal_scalar(value) + '"'

    def fields(values, definitions, automatic=False):
        if not isinstance(values, dict) or len(values) > 100:
            raise ValueError("Provide at most100 literal fields per native form")
        if automatic:
            required = set()
            for key, definition in definitions.items():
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
    # Native graphical tables use the installed tutorial's default exhaustion
    # semantics. A root display policy overrides them and reopens selection.
    lines = ([] if finite_graphics and mode == "apply" else
             ['_action="' + root_action + '"', '_error="display"', '_missing="display"'])
    if top:
        lines.extend(fields(top, specs.get("parameters", {}), mode == "apply"))
    order = list(known_forms) + [key for key in supplied if key not in known_forms]
    for form in order:
        if not isinstance(form, str) or not re.fullmatch(r"frm\d+", form):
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
