"""Pure, bounded, inert parser for vendor GuidoForm definitions.

This module extracts declared fields, literal bounds/defaults, enum choices,
and table structures from Surpac Guido form definitions without executing,
evaluating, or sourcing Tcl scripts.
"""

from __future__ import annotations
import re
from typing import Any, Dict, List, Optional, Tuple, Union

MAX_SOURCE_LENGTH: int = 1_000_000  # 1 MB maximum source length
MAX_NESTING_DEPTH: int = 32         # Maximum container nesting depth
MAX_FIELD_COUNT: int = 10_000       # Maximum declared fields per form


def _attach_dependencies(text, fields, tables):
    """Read the small literal dependency subset; never evaluate Tcl expressions.

    Read options as complete commands, so semicolons, callbacks and compound
    expressions cannot be mistaken for a simple inactive branch. Unknown
    conditions are retained and remain mandatory in automatic file preflight.
    """
    declaration = re.compile(r'(Guido\w+)\s+([A-Za-z][A-Za-z0-9_]*)\s+\{(.*)\}\s*', re.S)
    containers = {"GuidoForm", "GuidoPanel", "GuidoScrollPane", "GuidoTabbedPane",
                  "GuidoButtonGroupPanel", "GuidoTable"}
    expression = re.compile(
        r'-dependency\s+\{\s*"\[\s*\$([A-Za-z][A-Za-z0-9_]*)\s+'
        r'getCurrentValue\s*\]"\s*(==|!=)\s*"([^"\\{}\[\]$;\r\n]*)"\s*\}\s*')
    by_line = {}
    for metadata in [*fields.values(), *tables.values(),
                     *(column for table in tables.values() for column in table["columns"].values())]:
        by_line.setdefault(metadata["line"], []).append(metadata)

    def walk(source, first_line=1, inherited=(), depth=0):
        if depth > MAX_NESTING_DEPTH:
            return
        for local_line, command in iter_commands(source):
            match = declaration.fullmatch(command)
            if not match:
                continue
            widget, name, body = match.groups()
            line = first_line + local_line - 1
            conditions = list(inherited)
            for _, option in iter_commands(body):
                if re.match(r'-dependency(?:\s|$)', option):
                    parsed = expression.fullmatch(option)
                    conditions.append(dict(field=parsed[1], operator=parsed[2], value=parsed[3])
                                      if parsed else None)
            for metadata in by_line.get(line, ()):
                if metadata["name"] == name and conditions:
                    metadata["active_when"] = conditions
            if widget in containers:
                origin = line + command[:match.start(3)].count("\n")
                walk(body, origin, conditions, depth + 1)

    walk(text)


def iter_commands(text, issues=None):
    """Separate literal Tcl command text without evaluation or substitutions.

    This is a reader for the installed Guido declaration subset, not a Tcl
    interpreter. Nested script words stay intact, so callback text cannot become
    a top-level -command property. Unsupported/incomplete trailing text is omitted.
    """
    start, start_line, line = None, 1, 1
    braces, brackets, quoted, i = 0, 0, False, 0
    while i < len(text):
        char = text[i]
        if start is None:
            if char.isspace():
                line += char == "\n"
                i += 1
                continue
            if char == "#":
                while True:
                    end = text.find("\n", i)
                    if end < 0:
                        i = len(text)
                        break
                    comment = text[i:end].rstrip("\r")
                    i = end
                    if (len(comment) - len(comment.rstrip("\\"))) % 2 == 0:
                        break
                    # Tcl's backslash-newline pre-pass also extends comments.
                    line += 1
                    i += 1
                continue
            start, start_line = i, line
        if char == "\\" and i + 1 < len(text):
            line += text[i + 1] == "\n"
            i += 2
            continue
        if braces:
            braces += (char == "{") - (char == "}")
        elif char == '"':
            quoted = not quoted
        elif not quoted:
            if char == "{" and (i == start or text[i - 1].isspace()):
                braces = 1
            elif char == "[":
                brackets += 1
            elif char == "]" and brackets:
                brackets -= 1
        if char in "\n;" and not (braces or brackets or quoted):
            yield start_line, text[start:i].strip()
            start = None
        line += char == "\n"
        i += 1
    if start is not None and not (braces or brackets or quoted):
        yield start_line, text[start:].strip()
    elif start is not None and issues is not None:
        issues.append(dict(line=start_line, reason="Incomplete trailing command"))


class _Token:
    __slots__ = ("type", "value", "line")

    def __init__(self, token_type: str, value: str, line: int):
        self.type = token_type
        self.value = value
        self.line = line

    def __repr__(self) -> str:
        return f"Token({self.type}, {self.value!r}, line={self.line})"


def _tokenize(text: str) -> List[_Token]:
    """Lex inert Tcl text into tokens, stripping comments and preserving quotes/braces."""
    tokens: List[_Token] = []
    i = 0
    line = 1
    length = len(text)
    command_start = True

    while i < length:
        ch = text[i]

        # Whitespace
        if ch in (" ", "\t", "\r"):
            i += 1
            continue
        if ch == "\n":
            tokens.append(_Token("semi", "\n", line))
            command_start = True
            line += 1
            i += 1
            continue

        # Tcl replaces an explicit backslash-newline with whitespace before
        # reading commands. Preserve the source line without ending the command.
        if ch == "\\" and (text.startswith("\n", i + 1) or text.startswith("\r\n", i + 1)):
            i += 3 if text.startswith("\r\n", i + 1) else 2
            line += 1
            continue

        # A bare # is a Tcl comment only at command start. In a value list
        # it is literal data. Backslash-newline also continues comments.
        if ch == "#" and command_start:
            while i < length:
                end = text.find("\n", i)
                if end < 0:
                    i = length
                    break
                comment = text[i:end].rstrip("\r")
                i = end
                if (len(comment) - len(comment.rstrip("\\"))) % 2 == 0:
                    break
                line += 1
                i += 1
            continue

        # Braces
        if ch == "{":
            tokens.append(_Token("lbrace", "{", line))
            command_start = True
            i += 1
            continue
        if ch == "}":
            tokens.append(_Token("rbrace", "}", line))
            command_start = False
            i += 1
            continue

        # Double-quoted string
        if ch == '"':
            start_line = line
            i += 1
            chars: List[str] = []
            while i < length and text[i] != '"':
                if text[i] == "\\" and i + 1 < length:
                    chars.append(text[i + 1])
                    i += 2
                else:
                    if text[i] == "\n":
                        line += 1
                    chars.append(text[i])
                    i += 1
            if i >= length:
                raise ValueError(f"Unterminated quoted value at line {start_line}")
            i += 1  # consume closing quote
            tokens.append(_Token("string", "".join(chars), start_line))
            command_start = False
            continue

        # Semicolon (command separator in Tcl)
        if ch == ";":
            tokens.append(_Token("semi", ";", line))
            command_start = True
            i += 1
            continue

        # Naked word
        start_line = line
        chars = []
        while i < length and text[i] not in (" ", "\t", "\r", "\n", "{", "}", ";"):
            if text[i] == "\\" and (text.startswith("\n", i + 1) or text.startswith("\r\n", i + 1)):
                break
            if text[i] == "\\" and i + 1 < length:
                chars.append(text[i + 1])
                i += 2
                continue
            # Quotes inside an already-started bare word are literal, e.g.
            # the shipped DTM_VOL_REPORT" tip. They do not start a string.
            chars.append(text[i])
            i += 1
        word = "".join(chars)
        tokens.append(_Token("word", word, start_line))
        command_start = False

    return tokens


def _parse_literal(val_str: Any) -> Any:
    """Parse literal integer, float, boolean, or string.

    Dynamic expressions ($var, [cmd]) return None (not literal).
    """
    if not isinstance(val_str, str):
        return val_str
    if "$" in val_str or "[" in val_str:
        return None
    lower = val_str.lower()
    if lower == "true":
        return True
    if lower == "false":
        return False
    if re.match(r"^[+-]?\d+$", val_str):
        try:
            return int(val_str)
        except ValueError:
            pass
    if re.match(r"^[+-]?\d+\.\d+$", val_str):
        try:
            return float(val_str)
        except ValueError:
            pass
    # Strip quotes if wrapped
    if len(val_str) >= 2 and ((val_str[0] == '"' and val_str[-1] == '"') or (val_str[0] == "'" and val_str[-1] == "'")):
        return val_str[1:-1]
    return val_str


def _match_form_id(actual: str, expected: str) -> bool:
    """Check if actual form id matches expected form id (case-insensitive, optional 'frm' prefix)."""
    if not actual or not expected:
        return False
    act = actual.strip().lower()
    exp = expected.strip().lower()
    if act == exp:
        return True
    act_core = act[3:] if act.startswith("frm") else act
    exp_core = exp[3:] if exp.startswith("frm") else exp
    return act_core == exp_core


def parse_guido_form(text: str, expected_form_id: Optional[str] = None) -> Dict[str, Any]:
    """Parse a GuidoForm definition into declared metadata without Tcl execution.

    Args:
        text: The source text containing a GuidoForm definition.
        expected_form_id: Optional expected form identifier (e.g. '01234' or 'frm01234').

    Returns:
        dict: Structured form metadata including fields, tables, unsupported constructs,
              and completeness indicator.
    """
    if not isinstance(text, str):
        raise TypeError("Source text must be a string")
    if len(text) > MAX_SOURCE_LENGTH:
        raise ValueError(f"Source text size {len(text)} exceeds limit {MAX_SOURCE_LENGTH}")

    tokens = _tokenize(text)

    # Check structure before accepting any declaration. Reuse the same inert
    # command reader as menu discovery so callbacks, data and continued comments
    # cannot become top-level GuidoForm commands.
    brace_depth = 0
    for idx, tok in enumerate(tokens):
        brace_depth += (tok.type == "lbrace") - (tok.type == "rbrace")
        if brace_depth < 0:
            raise ValueError(f"Unmatched closing brace at line {tok.line}")
        if brace_depth > MAX_NESTING_DEPTH + 2:
            raise ValueError(f"Maximum nesting depth ({MAX_NESTING_DEPTH}) exceeded")
    if brace_depth:
        raise ValueError("Unterminated braced form source")

    form_idx = -1
    for origin, command in iter_commands(text):
        if re.match(r"GuidoForm(?:\s|$)", command):
            tokens = _tokenize(command)
            for tok in tokens:
                tok.line += origin - 1
            form_idx = 0
            break

    if form_idx == -1:
        return {
            "form_id": None,
            "fields": {},
            "tables": {},
            "unsupported": [{"type": "no_form_found", "message": "No GuidoForm declaration found in input text"}],
            "complete": False,
        }

    # Form ID
    if form_idx + 1 >= len(tokens):
        return {
            "form_id": None,
            "fields": {},
            "tables": {},
            "unsupported": [{"type": "syntax_error", "message": "GuidoForm without identifier"}],
            "complete": False,
        }

    form_id_tok = tokens[form_idx + 1]
    form_id_raw = form_id_tok.value
    if "$" in form_id_raw or "[" in form_id_raw:
        return {
            "form_id": None,
            "fields": {},
            "tables": {},
            "unsupported": [{"type": "dynamic_form_id", "raw": form_id_raw, "line": form_id_tok.line}],
            "complete": False,
        }

    form_id = form_id_raw

    # Check expected_form_id
    if expected_form_id is not None:
        if not _match_form_id(form_id, expected_form_id):
            return {
                "form_id": form_id,
                "expected_form_id": expected_form_id,
                "fields": {},
                "tables": {},
                "unsupported": [
                    {
                        "type": "form_id_mismatch",
                        "expected": expected_form_id,
                        "found": form_id,
                        "message": f"Expected form ID '{expected_form_id}', but found '{form_id}'",
                    }
                ],
                "complete": False,
            }

    # Locate opening brace of GuidoForm body
    cur = form_idx + 2
    if cur >= len(tokens) or tokens[cur].type != "lbrace":
        return {
            "form_id": form_id,
            "fields": {},
            "tables": {},
            "unsupported": [{"type": "syntax_error", "message": "Missing opening brace for GuidoForm"}],
            "complete": False,
        }
    cur += 1  # Skip opening brace

    fields: Dict[str, Dict[str, Any]] = {}
    tables: Dict[str, Dict[str, Any]] = {}
    unsupported: List[Dict[str, Any]] = []
    total_field_count = 0

    def skip_body() -> None:
        """Consume an opaque widget body, leaving its closing brace to caller."""
        nonlocal cur
        remaining = 0
        while cur < len(tokens):
            if tokens[cur].type == "rbrace" and not remaining:
                break
            remaining += (tokens[cur].type == "lbrace") - (tokens[cur].type == "rbrace")
            cur += 1

    def skip_command() -> None:
        """Ignore Tcl procedures/callback statements without reading their data."""
        nonlocal cur
        nesting = 0
        while cur < len(tokens):
            tok = tokens[cur]
            if not nesting and tok.type == "rbrace":
                break
            cur += 1
            if not nesting and tok.type == "semi":
                break
            nesting += (tok.type == "lbrace") - (tok.type == "rbrace")

    def read_option():
        """Consume one balanced option, keeping executable arguments opaque."""
        nonlocal cur
        option = tokens[cur]
        cur += 1
        args = []
        while cur < len(tokens):
            item = tokens[cur]
            if item.type in {"rbrace", "semi"}:
                if item.type == "semi":
                    cur += 1
                break
            if item.type == "word" and (item.value.startswith("Guido") or
                    len(item.value) > 1 and item.value[0] == "-" and
                    (item.value[1].isalpha() or item.value[1] == "_")):
                break
            cur += 1
            if item.type == "lbrace":
                nesting = 1
                while cur < len(tokens):
                    item = tokens[cur]
                    cur += 1
                    nesting += (item.type == "lbrace") - (item.type == "rbrace")
                    if not nesting:
                        break
                    if item.type != "semi":
                        args.append(item.value)
            else:
                args.append(item.value)
        dynamic = [a for a in args if isinstance(a, str) and ("$" in a or "[" in a)]
        unsupported.extend(dict(type="dynamic_option", option=option.value, raw=a, line=option.line)
                           for a in dynamic)
        return option.value, None if dynamic else args

    def parse_container_options(
        parent_label: Optional[str], parent_tip: Optional[str], depth: int
    ) -> Dict[str, List[Any]]:
        nonlocal cur, total_field_count
        if depth > MAX_NESTING_DEPTH:
            raise ValueError(f"Maximum nesting depth ({MAX_NESTING_DEPTH}) exceeded")

        options: Dict[str, List[Any]] = {}
        current_label = parent_label
        current_tip = parent_tip

        while cur < len(tokens) and tokens[cur].type != "rbrace":
            tok = tokens[cur]

            # Skip semicolons
            if tok.type == "semi":
                cur += 1
                continue

            # Option: word starting with - followed by letter or underscore
            if tok.type == "word" and tok.value.startswith("-") and len(tok.value) > 1 and (tok.value[1].isalpha() or tok.value[1] == "_"):
                opt_name, args = read_option()
                if args is not None:
                    options[opt_name] = args
                    if opt_name == "-label" and args:
                        current_label = args[0]
                    elif opt_name == "-tip" and args:
                        current_tip = args[0]
                continue

            # Widget declaration
            if tok.type == "word" and tok.value.startswith("Guido"):
                widget_type = tok.value
                widget_line = tok.line
                cur += 1
                if cur >= len(tokens):
                    break
                name_tok = tokens[cur]
                widget_name = name_tok.value
                cur += 1

                # Dynamic widget name check
                if "$" in widget_name or "[" in widget_name:
                    unsupported.append({
                        "type": "dynamic_widget_name",
                        "raw": widget_name,
                        "line": widget_line,
                    })
                    # Skip its body if present
                    if cur < len(tokens) and tokens[cur].type == "lbrace":
                        skip_depth = 1
                        cur += 1
                        while cur < len(tokens) and skip_depth > 0:
                            if tokens[cur].type == "lbrace":
                                skip_depth += 1
                            elif tokens[cur].type == "rbrace":
                                skip_depth -= 1
                            cur += 1
                    continue

                if cur < len(tokens) and tokens[cur].type == "lbrace":
                    cur += 1  # Enter widget body
                    parse_widget(widget_type, widget_name, widget_line, current_label, current_tip, depth + 1)
                    if cur < len(tokens) and tokens[cur].type == "rbrace":
                        cur += 1  # Exit widget body
                continue

            # Non-declaration Tcl commands are opaque, including all their
            # braced data. A fake Guido widget inside a proc/if is not a field.
            unsupported.append({
                "type": "unhandled_command",
                "token": tok.value,
                "line": tok.line,
            })
            skip_command()

        return options

    def parse_widget(
        widget_type: str,
        widget_name: str,
        widget_line: int,
        parent_label: Optional[str],
        parent_tip: Optional[str],
        depth: int,
    ) -> None:
        nonlocal cur, total_field_count

        # Visual containers (GuidoPanel, GuidoScrollPane)
        if widget_type in ("GuidoPanel", "GuidoScrollPane", "GuidoTabbedPane"):
            parse_container_options(parent_label, parent_tip, depth)
            return

        # Visual labels and fillers are purely cosmetic
        if widget_type in ("GuidoLabel", "GuidoFiller"):
            # Their content is display data, not a parent for input widgets.
            skip_body()
            return

        # Button group panel with nested radio buttons
        if widget_type == "GuidoButtonGroupPanel":
            radio_values: List[str] = []
            radio_labels: List[str] = []
            default_radio_val: Optional[str] = None
            panel_options: Dict[str, List[Any]] = {}

            while cur < len(tokens) and tokens[cur].type != "rbrace":
                tok = tokens[cur]
                if tok.type == "word" and tok.value.startswith("-") and len(tok.value) > 1 and (tok.value[1].isalpha() or tok.value[1] == "_"):
                    opt_name, args = read_option()
                    if args is not None:
                        panel_options[opt_name] = args
                    continue

                if tok.type == "word" and tok.value == "GuidoRadioButton":
                    cur += 1
                    r_name = tokens[cur].value if cur < len(tokens) else "radio"
                    cur += 1
                    if cur < len(tokens) and tokens[cur].type == "lbrace":
                        cur += 1
                        r_opts = parse_container_options(parent_label, parent_tip, depth + 1)
                        caption = r_opts["-caption"][0] if "-caption" in r_opts and r_opts["-caption"] else r_name
                        sel_val = r_opts["-selected_value"][0] if "-selected_value" in r_opts and r_opts["-selected_value"] else caption
                        radio_labels.append(caption)
                        radio_values.append(sel_val)
                        if "-default" in r_opts and r_opts["-default"] and r_opts["-default"][0].lower() == "true":
                            default_radio_val = sel_val
                        if cur < len(tokens) and tokens[cur].type == "rbrace":
                            cur += 1
                    continue
                skip_command()

            total_field_count += 1
            if total_field_count > MAX_FIELD_COUNT:
                raise ValueError(f"Maximum field count ({MAX_FIELD_COUNT}) exceeded")

            eff_label = panel_options["-label"][0] if "-label" in panel_options and panel_options["-label"] else parent_label
            eff_tip = panel_options["-tip"][0] if "-tip" in panel_options and panel_options["-tip"] else parent_tip

            fields[widget_name] = {
                "name": widget_name,
                "kind": "enum",
                "widget": "GuidoButtonGroupPanel",
                "values": radio_values,
                "labels": radio_labels,
                "line": widget_line,
                "label": eff_label,
                "tip": eff_tip,
                "default": default_radio_val,
            }
            return

        # ComboBox (always an enum)
        if widget_type == "GuidoComboBox":
            opts = parse_container_options(parent_label, parent_tip, depth)
            values: List[str] = []
            if "-value_in" in opts:
                values = opts["-value_in"]
            elif "-values" in opts:
                values = opts["-values"]
            elif "-strings" in opts:
                values = opts["-strings"]

            labels = opts.get("-strings", values)
            def_val = _parse_literal(opts["-default"][0]) if "-default" in opts and opts["-default"] else None

            total_field_count += 1
            if total_field_count > MAX_FIELD_COUNT:
                raise ValueError(f"Maximum field count ({MAX_FIELD_COUNT}) exceeded")

            fields[widget_name] = {
                "name": widget_name,
                "kind": "enum",
                "widget": "GuidoComboBox",
                "values": values,
                "labels": labels,
                "line": widget_line,
                "label": opts["-label"][0] if "-label" in opts and opts["-label"] else parent_label,
                "tip": opts["-tip"][0] if "-tip" in opts and opts["-tip"] else parent_tip,
                "default": def_val,
                "null": _parse_literal(opts["-null"][0]) if "-null" in opts and opts["-null"] else None,
                "display_length": _parse_literal(opts["-display_length"][0]) if "-display_length" in opts and opts["-display_length"] else None,
            }
            return

        # These native browser widgets hold one field value. Their runtime
        # database/font/palette lists and callbacks are not evaluated here.
        # Only explicit literal options can declare bounds or enum choices.
        if widget_type in (
            "GuidoField", "GuidoBMAttributeBrowser", "GuidoColumnValueBrowser",
            "GuidoDatabaseTableBrowser", "GuidoTableFieldBrowser",
            "GuidoColourBrowserField", "GuidoSymbolBrowserField", "GuidoFontNameBrowser",
            "GuidoSlider",
        ):
            opts = parse_container_options(parent_label, parent_tip, depth)
            is_enum = bool("-strings" in opts or "-values" in opts or "-value_in" in opts)

            total_field_count += 1
            if total_field_count > MAX_FIELD_COUNT:
                raise ValueError(f"Maximum field count ({MAX_FIELD_COUNT}) exceeded")

            field_dict: Dict[str, Any] = {
                "name": widget_name,
                "kind": "enum" if is_enum else "field",
                "widget": widget_type,
                "line": widget_line,
                "label": opts["-label"][0] if "-label" in opts and opts["-label"] else parent_label,
                "tip": opts["-tip"][0] if "-tip" in opts and opts["-tip"] else parent_tip,
                "format": opts["-format"][0] if "-format" in opts and opts["-format"] else None,
                "default": _parse_literal(opts["-default"][0]) if "-default" in opts and opts["-default"] else None,
                "low_bound": _parse_literal(opts["-low_bound"][0]) if "-low_bound" in opts and opts["-low_bound"] else None,
                "high_bound": _parse_literal(opts["-high_bound"][0]) if "-high_bound" in opts and opts["-high_bound"] else None,
                "max_length": _parse_literal(opts["-max_length"][0]) if "-max_length" in opts and opts["-max_length"] else None,
                "display_length": _parse_literal(opts["-display_length"][0]) if "-display_length" in opts and opts["-display_length"] else None,
                "null": _parse_literal(opts["-null"][0]) if "-null" in opts and opts["-null"] else None,
                "translate": opts["-translate"][0] if "-translate" in opts and opts["-translate"] else None,
                "link": opts["-link"][0] if "-link" in opts and opts["-link"] else None,
            }

            if is_enum:
                vals = opts.get("-values", opts.get("-value_in", opts.get("-strings", [])))
                field_dict["values"] = vals
                field_dict["labels"] = opts.get("-strings", vals)

            if widget_type == "GuidoSlider":
                # Guido sliders use minimum/maximum instead of field bounds.
                field_dict["format"] = field_dict["format"] or "double"
                for option, key in (("-minimum", "low_bound"), ("-maximum", "high_bound"),
                                    ("-increment", "increment")):
                    if opts.get(option):
                        field_dict[key] = _parse_literal(opts[option][0])

            fields[widget_name] = field_dict
            return

        # File browser field
        if widget_type == "GuidoFileBrowserField":
            opts = parse_container_options(parent_label, parent_tip, depth)
            total_field_count += 1
            if total_field_count > MAX_FIELD_COUNT:
                raise ValueError(f"Maximum field count ({MAX_FIELD_COUNT}) exceeded")

            fields[widget_name] = {
                "name": widget_name,
                "kind": "file",
                "widget": "GuidoFileBrowserField",
                "line": widget_line,
                "label": opts["-label"][0] if "-label" in opts and opts["-label"] else parent_label,
                "tip": opts["-tip"][0] if "-tip" in opts and opts["-tip"] else parent_tip,
                "file_mask": opts["-file_mask"][0] if "-file_mask" in opts and opts["-file_mask"] else None,
                "file_access": opts["-file_access"][0] if "-file_access" in opts and opts["-file_access"] else None,
                "format": opts["-format"][0] if "-format" in opts and opts["-format"] else None,
                "link": opts["-link"][0] if "-link" in opts and opts["-link"] else None,
                "null": _parse_literal(opts["-null"][0]) if "-null" in opts and opts["-null"] else None,
                "max_length": _parse_literal(opts["-max_length"][0]) if "-max_length" in opts and opts["-max_length"] else None,
                "display_length": _parse_literal(opts["-display_length"][0]) if "-display_length" in opts and opts["-display_length"] else None,
                "translate": opts["-translate"][0] if "-translate" in opts and opts["-translate"] else None,
            }
            return

        # Checkbox field
        if widget_type == "GuidoCheckBox":
            opts = parse_container_options(parent_label, parent_tip, depth)
            total_field_count += 1
            if total_field_count > MAX_FIELD_COUNT:
                raise ValueError(f"Maximum field count ({MAX_FIELD_COUNT}) exceeded")

            fields[widget_name] = {
                "name": widget_name,
                "kind": "checkbox",
                "widget": "GuidoCheckBox",
                "selected_value": opts["-selected_value"][0] if opts.get("-selected_value") else None,
                "unselected_value": opts["-unselected_value"][0] if opts.get("-unselected_value") else None,
                "line": widget_line,
                "label": opts["-label"][0] if "-label" in opts and opts["-label"] else parent_label,
                "tip": opts["-tip"][0] if "-tip" in opts and opts["-tip"] else parent_tip,
                "default": _parse_literal(opts["-default"][0]) if "-default" in opts and opts["-default"] else None,
            }
            return

        # GuidoTable: must report table structure and NOT flatten columns to scalar fields
        if widget_type == "GuidoTable":
            table_opts: Dict[str, List[Any]] = {}
            columns: Dict[str, Dict[str, Any]] = {}

            while cur < len(tokens) and tokens[cur].type != "rbrace":
                tok = tokens[cur]
                if tok.type == "word" and tok.value.startswith("-") and len(tok.value) > 1 and (tok.value[1].isalpha() or tok.value[1] == "_"):
                    opt_name, args = read_option()
                    if args is not None:
                        table_opts[opt_name] = [_parse_literal(a) for a in args]
                    continue

                if tok.type == "word" and tok.value.startswith("Guido"):
                    col_type = tok.value
                    col_line = tok.line
                    cur += 1
                    col_name = tokens[cur].value if cur < len(tokens) else "col"
                    cur += 1
                    if cur < len(tokens) and tokens[cur].type == "lbrace":
                        cur += 1
                        col_opts = parse_container_options(parent_label, parent_tip, depth + 1)
                        if col_type not in ("GuidoLabel", "GuidoFiller"):
                            is_col_enum = bool(col_type == "GuidoComboBox" or "-strings" in col_opts or "-values" in col_opts or "-value_in" in col_opts)
                            c_dict: Dict[str, Any] = {
                                "name": col_name,
                                "kind": ("enum" if is_col_enum else "file" if col_type == "GuidoFileBrowserField"
                                         else "checkbox" if col_type == "GuidoCheckBox" else "field"),
                                "widget": col_type,
                                **({"selected_value": col_opts["-selected_value"][0] if col_opts.get("-selected_value") else None,
                                    "unselected_value": col_opts["-unselected_value"][0] if col_opts.get("-unselected_value") else None}
                                   if col_type == "GuidoCheckBox" else {}),
                                "line": col_line,
                                "label": col_opts["-label"][0] if "-label" in col_opts and col_opts["-label"] else None,
                                "format": col_opts["-format"][0] if "-format" in col_opts and col_opts["-format"] else None,
                                "null": _parse_literal(col_opts["-null"][0]) if col_opts.get("-null") else None,
                                "default": _parse_literal(col_opts["-default"][0]) if "-default" in col_opts and col_opts["-default"] else None,
                                "low_bound": _parse_literal(col_opts["-low_bound"][0]) if col_opts.get("-low_bound") else None,
                                "high_bound": _parse_literal(col_opts["-high_bound"][0]) if col_opts.get("-high_bound") else None,
                                "file_mask": col_opts["-file_mask"][0] if col_opts.get("-file_mask") else None,
                                "max_length": _parse_literal(col_opts["-max_length"][0]) if "-max_length" in col_opts and col_opts["-max_length"] else None,
                                "display_length": _parse_literal(col_opts["-display_length"][0]) if "-display_length" in col_opts and col_opts["-display_length"] else None,
                                "tip": col_opts["-tip"][0] if "-tip" in col_opts and col_opts["-tip"] else None,
                            }
                            if is_col_enum:
                                vals = col_opts.get("-values", col_opts.get("-value_in", col_opts.get("-strings", [])))
                                c_dict["values"] = vals
                                c_dict["labels"] = col_opts.get("-strings", vals)
                            columns[col_name] = c_dict
                        if cur < len(tokens) and tokens[cur].type == "rbrace":
                            cur += 1
                    continue
                skip_command()

            tables[widget_name] = {
                "name": widget_name,
                "line": widget_line,
                "instances": table_opts.get("-instances"),
                "interactive": table_opts.get("-interactive", [None])[0],
                "position": table_opts.get("-position", [None])[0],
                "columns": columns,
            }
            unsupported.append({
                "type": "table",
                "name": widget_name,
                "line": widget_line,
                "message": f"Table '{widget_name}' requires multi-row / structured handling",
            })
            return

        # Unsupported / unknown widget
        unsupported.append({
            "type": "unknown_widget",
            "widget": widget_type,
            "name": widget_name,
            "line": widget_line,
        })
        # Unknown widgets may contain executable scripts rather than layout.
        # Keep their contents opaque; later known siblings remain discoverable.
        skip_body()

    # Parse top-level form options and children
    form_options = parse_container_options(None, None, 1)
    form_label = form_options["-label"][0] if "-label" in form_options and form_options["-label"] else None
    form_tip = form_options["-tip"][0] if "-tip" in form_options and form_options["-tip"] else None
    form_help_id = _parse_literal(form_options["-help_id"][0]) if "-help_id" in form_options and form_options["-help_id"] else None

    _attach_dependencies(text, fields, tables)
    complete = (len(unsupported) == 0 and bool(form_id))

    return {
        "form_id": form_id,
        "label": form_label,
        "tip": form_tip,
        "help_id": form_help_id,
        "fields": fields,
        "tables": tables,
        "unsupported": unsupported,
        "complete": complete,
    }
