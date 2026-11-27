"""Compile inert Guido declarations, retaining include and command provenance."""

from __future__ import annotations

from collections import Counter, OrderedDict
from copy import deepcopy
from dataclasses import dataclass
from enum import StrEnum
import hashlib
import json
import math
from pathlib import Path, PurePosixPath
import re
from threading import Lock

from .native_form_definitions import MAX_SOURCE_LENGTH, iter_commands, parse_guido_form
from .native_form_records import _words
from .native_tutorials import decode_source


class FormTier(StrEnum):
    DISCOVERABLE = 'DISCOVERABLE'
    VALIDATABLE = 'VALIDATABLE'
    UNATTENDED_SUBMITTABLE = 'UNATTENDED_SUBMITTABLE'


@dataclass(frozen=True)
class FormAssociation:
    """Trusted command catalogue evidence pinned to the exact composite."""
    document_id: str
    form_id: str
    command: str
    composite_sha256: str
    evidence_ref: str


_IDENT = r'[A-Za-z_][A-Za-z0-9_]*'
_DECL = re.compile(rf'(Guido\w+)\s+({_IDENT})\s+\{{(.*)\}}\s*', re.S)
_GET_VALUE = re.compile(rf'\[\s*\$({_IDENT})\s+getCurrentValue\s*\]')
_VAR = re.compile(rf'\$(?:({_IDENT})|\{{({_IDENT})\}})')
_NUMBER = r'[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?'
_TOKEN = re.compile(rf'\s*({_GET_VALUE.pattern}|\$(?:{_IDENT}|\{{{_IDENT}\}})|"[^"\\\r\n]*"|'
                    rf'\{{[^{{}}\[\]$;]*\}}|&&|\|\||==|!=|<=|>=|[!<>()]|{_NUMBER}|{_IDENT})')
_CALLBACK = re.compile(r'-(action|validation|command|callback)\b\s*(.*)', re.S)
_SENSITIVE = re.compile(r'password|passwd|credentials?|oauth|secret|access_?token|licen[cs]e', re.I)
_BLAST_DESIGN = re.compile(r'\b(?:EXPLOSIVES?|DETONAT\w*|'
                           r'(?:BLAST(?:ING)?|CHARG(?:E|ING)|FIRING)\s+(?:DESIGN|PARAMETERS?|TIMING|SEQUENCE))\b')
_STATE_CALLBACK = re.compile(r'\b(open|file|exec|source|puts|socket|SclFunction|GuidoExecServer)\b', re.I)
_SCRIPT_INCLUDE = re.compile(r'(GuidoScript|include|source)\s+(.+)\s*', re.S)
_LOCAL_INCLUDE = re.compile(r'(?:forms/|\$(?:tclPath|tcl_path)/)?([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*\.tcl)', re.I)


def _literal(token):
    if token.startswith('"') and token.endswith('"'):
        return token[1:-1]
    if re.fullmatch(_NUMBER, token):
        number = int(token) if re.fullmatch(r'[+-]?\d+', token) else float(token)
        if not math.isfinite(number):
            raise ValueError('Dependency has a nonfinite literal')
        return number
    return {'true': True, 'false': False}.get(token, token)


def parse_dependency(source):
    """Read only literal values and getCurrentValue field references."""
    if not isinstance(source, str) or len(source) > 4096:
        raise ValueError('Invalid dependency expression length')
    source = source.strip()
    if source.startswith('{') and source.endswith('}'):
        source = source[1:-1].strip()
    tokens, i = [], 0
    while i < len(source):
        match = _TOKEN.match(source, i)
        if match is None or len(tokens) >= 256:
            raise ValueError('Unsupported or oversized dependency expression')
        tokens.append(match[1])
        i = match.end()
    index = 0

    def peek():
        return tokens[index] if index < len(tokens) else None

    def take():
        nonlocal index
        token = peek()
        if token is None:
            raise ValueError('Incomplete dependency expression')
        index += 1
        return token

    def atom(depth):
        if depth > 32:
            raise ValueError('Dependency nesting limit exceeded')
        token = take()
        if token == '(':
            value = expr(1, depth + 1)
            if take() != ')':
                raise ValueError('Expected closing dependency parenthesis')
            return value
        if token == '!':
            return {'op': '!', 'value': atom(depth + 1)}
        unquoted = token[1:-1] if token.startswith('"') else token
        get_value = _GET_VALUE.fullmatch(unquoted)
        variable = _VAR.fullmatch(unquoted)
        if get_value or variable:
            return {'field': get_value[1] if get_value else variable[1] or variable[2]}
        if token.startswith('{'):
            words = _words(token[1:-1])
            if any(kind == 'body' for kind, _, _ in words):
                raise ValueError('Dependency list must consist of literal values')
            return {'literal': [word if kind == 'string' else _literal(word) for kind, word, _ in words]}
        if any(char in unquoted for char in '$[];') or token in precedence or token == ')':
            raise ValueError('Unsupported dependency operand')
        return {'literal': _literal(token)}

    precedence = {'||': 1, '&&': 2, 'in': 3, 'ni': 3, '==': 3, '!=': 3, 'eq': 3, 'ne': 3,
                  '<': 3, '<=': 3, '>': 3, '>=': 3}

    def expr(minimum, depth):
        left = atom(depth)
        while precedence.get(peek(), 0) >= minimum:
            op = take()
            right = expr(precedence[op] + 1, depth + 1)
            if op in ('in', 'ni') and not (isinstance(right.get('literal'), list) or 'field' in right):
                raise ValueError('Dependency membership requires a literal list or field')
            left = {'op': op, 'left': left, 'right': right}
        return left

    ast = expr(1, 0)
    if peek() is not None:
        raise ValueError('Unexpected trailing dependency token')
    return ast


def _truth(value):
    if type(value) is str:
        return {'true': True, 'yes': True, 'on': True, '1': True, 'false': False,
                'no': False, 'off': False, '0': False}.get(value.casefold())
    return bool(value) if type(value) in (bool, int, float) else None


def evaluate_dependency(ast, fields):
    """Return True, False or None for an unresolved condition."""
    def evaluate(node):
        if 'field' in node:
            return fields.get(node['field'])
        if 'literal' in node:
            return node['literal']
        op = node['op']
        if op == '!':
            value = _truth(evaluate(node['value']))
            return None if value is None else not value
        left = evaluate(node['left'])
        if op in ('&&', '||'):
            decisive = op == '||'
            left = _truth(left)
            if left is decisive:
                return decisive
            right = _truth(evaluate(node['right']))
            if right is decisive:
                return decisive
            return None if left is None or right is None else not decisive
        right = evaluate(node['right'])
        if left is None or right is None:
            return None
        if op in ('in', 'ni'):
            return (left in right) == (op == 'in') if isinstance(right, (tuple, list)) else None
        if op in ('eq', 'ne'):
            return (str(left) == str(right)) == (op == 'eq')
        # Numeric field values are often returned by Guido as strings.
        if type(left) in (int, float) or type(right) in (int, float):
            try:
                left, right = float(left), float(right)
            except (ValueError, TypeError, OverflowError):
                return None
            if not math.isfinite(left) or not math.isfinite(right):
                return None
        if op in ('==', '!='):
            return (left == right) == (op == '==')
        try:
            return {'<': lambda: left < right, '<=': lambda: left <= right,
                    '>': lambda: left > right, '>=': lambda: left >= right}[op]()
        except TypeError:
            return None

    return _truth(evaluate(ast))


def _references(ast):
    if not ast:
        return set()
    if 'field' in ast:
        return {ast['field']}
    return set().union(*(_references(ast.get(key)) for key in ('value', 'left', 'right'))) if 'op' in ast else set()


def _unattended_eligible(form, issues):
    return (not issues and form['dependencies_resolvable'] and not form['runtime_declaration']
            and not form['sensitive_fields_excluded'] and not form['unsupported']
            and all(cb['file_effect'] == 'NONE' for cb in form['callback_summaries']))


class FormCompiler:
    def __init__(self, forms_dir, *, associations=()):
        self.root = Path(forms_dir).resolve(strict=True)
        if not self.root.is_dir():
            raise ValueError('Select an installed forms directory')
        self._associations = tuple(associations)

    def scan(self):
        paths = sorted(path for path in self.root.rglob('*') if path.suffix.casefold() == '.tcl' and path.is_file())
        if len(paths) > 5000:
            raise ValueError('Installed form inventory exceeds 5000 files')
        inventory = []
        for path in paths:
            document_id = 'Forms/' + path.relative_to(self.root).as_posix()
            try:
                inventory.append(self.compile(document_id))
            except (OSError, ValueError):
                inventory.append(dict(document_id=document_id, composite_sha256=None, tier=FormTier.DISCOVERABLE,
                    dependencies=[], forms=[], issues=[dict(source_file=document_id, line=1, reason='UNREADABLE_DECLARATION')]))
        return inventory

    def compile(self, document_id, *, expected_sha256=None):
        if not isinstance(document_id, str) or not document_id.startswith('Forms/'):
            raise ValueError('Use an exact Forms/name.tcl document ID')
        name = document_id.removeprefix('Forms/')
        relative = PurePosixPath(name)
        if (relative.is_absolute() or relative.as_posix() != name or relative.suffix.casefold() != '.tcl'
                or any(not re.fullmatch(r'[A-Za-z0-9_.-]+', part) or part in ('.', '..') for part in relative.parts)):
            raise ValueError('Invalid or redirected form document ID')
        sources, forms, issues = {}, [], []
        total = includes = 0

        def note(file, line, reason):
            issues.append(dict(source_file='Forms/' + file, line=line, reason=reason))

        def load(file, stack):
            nonlocal total
            if file.casefold() in {item.casefold() for item in stack} or len(stack) >= 12 or len(sources) >= 64:
                raise ValueError('Cyclic or oversized form include graph')
            if file in sources:
                return sources[file][1]
            path = (self.root / file).resolve(strict=True)
            if not path.is_relative_to(self.root) or not path.is_file():
                raise ValueError('Form include is redirected outside the installed inventory')
            with path.open('rb') as stream:
                raw = stream.read(MAX_SOURCE_LENGTH + 1)
            total += len(raw)
            if len(raw) > MAX_SOURCE_LENGTH or total > 4 * 1024**2:
                raise ValueError('Form source exceeds the bounded reader')
            text = decode_source(raw)
            sources[file] = (hashlib.sha256(raw).hexdigest(), text)
            return text

        def include(command, file, line, stack):
            nonlocal includes
            match = _SCRIPT_INCLUDE.fullmatch(command)
            if match is None:
                return None
            includes += 1
            if includes > 256:
                raise ValueError('Form include expansion exceeds 256 occurrences')
            target = match[2].strip().strip('"')
            if match[1] == 'GuidoScript' and not target.startswith('forms/'):
                note(file, line, 'OPAQUE_SCRIPT_INCLUDE')
                return ()
            parsed = _LOCAL_INCLUDE.fullmatch(target)
            if not parsed or any(part in ('..', '.') for part in PurePosixPath(parsed[1]).parts):
                note(file, line, 'OPAQUE_OR_REDIRECTED_INCLUDE')
                return ()
            selected = parsed[1]
            if '/' not in target or target.startswith(('forms/', '$')):
                # Relative includes resolve beside the declaration; forms/ is root-relative.
                if not target.startswith('forms/') and '/' in file:
                    selected = str(PurePosixPath(file).parent / selected)
            try:
                return selected, load(selected, stack), (*stack, selected)
            except (OSError, ValueError) as error:
                note(file, line, 'INCLUDE_CYCLE_OR_LIMIT' if isinstance(error, ValueError) and
                     str(error).startswith('Cyclic') else 'INCLUDE_UNAVAILABLE')
                return ()

        def declarations(body, file, origin, stack, guarded=False, depth=0):
            if depth > 32:
                note(file, origin, 'DECLARATION_NESTING_LIMIT')
                return
            incomplete = []
            for local, command in iter_commands(body, incomplete):
                line = origin + local - 1
                match = _DECL.fullmatch(command)
                if match and match[1] == 'GuidoForm':
                    forms.append(build_form(match, command, file, line, stack, guarded))
                    if len(forms) > 256:
                        raise ValueError('Too many form declarations in one composite')
                    continue
                reference = include(command, file, line, stack)
                if reference:
                    selected, text, parents = reference
                    declarations(text, selected, 1, parents, guarded, depth + 1)
                elif reference is None and re.match(r'(if|elseif|else|proc|foreach|for|while)\b', command):
                    # Read literal script bodies for discovery. A branch/procedure
                    # declaration still depends on runtime execution to exist.
                    try:
                        words = _words(command)
                    except ValueError:
                        words = []
                    for kind, text, offset in words[1:]:
                        if kind == 'body' and re.search(r'\bGuidoForm\s', text):
                            declarations(text, file, line + command[:offset].count('\n'), stack, True, depth + 1)
                elif reference is None and re.search(r'\bGuidoForm\s', command) and command.startswith('GuidoForm'):
                    note(file, line, 'DYNAMIC_FORM_DECLARATION')
                elif reference is None and re.match(r'(exec|open|file|socket|puts|GuidoExecServer)\b', command):
                    note(file, line, 'OPAQUE_FILE_EFFECT')
            for problem in incomplete:
                note(file, origin + problem['line'] - 1, 'INCOMPLETE_TCL_COMMAND')

        def build_form(match, command, file, line, stack, guarded):
            _, form_id, body = match.groups()
            callbacks, conditions, source_map, rendered = [], {}, {}, []
            sensitive_fields = False

            def append(text, file, line, condition_set=()):
                index = len(rendered) + 1
                source_map[index] = dict(source_file='Forms/' + file, line=line)
                if condition_set:
                    conditions[index] = condition_set
                rendered.extend(text.split('\n'))

            def walk(source, file, origin, stack, inherited, owner, depth):
                nonlocal sensitive_fields
                if depth > 32:
                    note(file, origin, 'WIDGET_NESTING_LIMIT')
                    return
                incomplete = []
                commands = list(iter_commands(source, incomplete))
                own = []
                for local, value in commands:
                    if re.match(r'-dependency\b', value):
                        try:
                            own.append(parse_dependency(re.sub(r'^-dependency\s*', '', value)))
                        except (ValueError, OverflowError):
                            own.append(None)
                            note(file, origin + local - 1, 'OPAQUE_DEPENDENCY')
                current = (*inherited, *own)
                if owner is not None and current:
                    conditions[owner] = current
                for local, value in commands:
                    at = origin + local - 1
                    callback = _CALLBACK.fullmatch(value)
                    if callback:
                        kind, raw = callback.groups()
                        trigger = re.match(r'\s*([A-Za-z_]+)\s+\{', raw) if kind == 'action' else None
                        trivial = raw.strip() in ('', '{}', '{return}', '{return 1}', '{return 0}')
                        callbacks.append(dict(kind=kind, source_file='Forms/' + file, line=at,
                            trigger=trigger[1] if trigger else None, sha256=hashlib.sha256(raw.encode()).hexdigest(),
                            inert_callback_present=True, file_effect=('NONE' if trivial else
                                'POSSIBLE' if _STATE_CALLBACK.search(raw) else 'UNKNOWN')))
                        continue
                    if re.match(r'-dependency\b', value):
                        continue
                    reference = include(value, file, at, stack)
                    if reference:
                        selected, text, parents = reference
                        walk(text, selected, 1, parents, current, owner, depth + 1)
                        continue
                    if reference is not None:
                        continue
                    widget = _DECL.fullmatch(value)
                    if widget:
                        if _SENSITIVE.search(widget[2]):
                            sensitive_fields = True
                            continue
                        idx = len(rendered) + 1
                        append(f'{widget[1]} {widget[2]} {{', file, at, current)
                        walk(widget[3], file, at + value[:widget.start(3)].count('\n'), stack, current, idx, depth + 1)
                        append('}', file, at)
                    elif value.startswith('-'):
                        append(value, file, at)
                    else:
                        note(file, at, 'OPAQUE_WIDGET_COMMAND')
                for problem in incomplete:
                    note(file, origin + problem['line'] - 1, 'INCOMPLETE_WIDGET_COMMAND')

            append(f'GuidoForm {form_id} {{', file, line)
            walk(body, file, line + command[:match.start(3)].count('\n'), stack, (), 1, 0)
            append('}', file, line)
            try:
                definition = parse_guido_form('\n'.join(rendered))
            except ValueError:
                note(file, line, 'LITERAL_FORM_PARSE_ERROR')
                definition = dict(fields={}, tables={}, unsupported=[dict(type='parse_error')])
            for item in definition['unsupported']:
                item.pop('raw', None)
                if 'line' in item:
                    item.update(source_map.get(item['line'], dict(source_file='Forms/' + file, line=line)))
            fields, tables = definition['fields'], definition['tables']
            metadata = [*fields.values(), *tables.values(), *(col for table in tables.values() for col in table['columns'].values())]
            for item in metadata:
                item['active_when'] = list(conditions.get(item['line'], ()))
                item.update(source_map.get(item['line'], dict(source_file='Forms/' + file, line=line)))
            field_names = Counter(item['name'] for item in metadata)
            all_dependencies = [ast for group in conditions.values() for ast in group]
            resolvable = all(ast is not None and all(field_names[name] == 1 for name in _references(ast))
                             for ast in all_dependencies)
            return dict(definition, form_id=form_id, source_file='Forms/' + file, line=line,
                        runtime_declaration=guarded, sensitive_fields_excluded=sensitive_fields,
                        callback_summaries=callbacks, inert_callback_present=bool(callbacks),
                        dependencies_resolvable=resolvable)

        declarations(load(name, ()), name, 1, (name,))
        manifest = sorted((file, values[0]) for file, values in sources.items())
        digest = hashlib.sha256(json.dumps(manifest, separators=(',', ':')).encode()).hexdigest()
        if expected_sha256 is not None and digest != expected_sha256:
            raise ValueError('Composite form SHA-256 differs from the selected revision')
        for form in forms:
            proofs = [proof for proof in self._associations if proof.document_id == document_id
                      and proof.form_id == form['form_id'] and proof.composite_sha256 == digest
                      and proof.command and proof.evidence_ref]
            commands = sorted({proof.command for proof in proofs})
            form['command_associations'] = [dict(command=proof.command, evidence_ref=proof.evidence_ref) for proof in proofs]
            validated = bool(form['fields'] or form['tables']) or bool(form.get('complete'))
            unattended = validated and len(commands) == 1 and _unattended_eligible(form, issues)
            form['tier'] = (FormTier.UNATTENDED_SUBMITTABLE if unattended else
                            FormTier.VALIDATABLE if validated else FormTier.DISCOVERABLE)
        tiers = tuple(FormTier)
        return dict(document_id=document_id, composite_sha256=digest,
                    tier=min((form['tier'] for form in forms), key=tiers.index, default=FormTier.DISCOVERABLE),
                    dependencies=[dict(source_file='Forms/' + file, sha256=sha) for file, sha in manifest],
                    forms=forms, issues=issues)


def discover_verified_form_associations(surpac_share_dir, forms_dir, *, firewall=None) -> tuple[FormAssociation, ...]:
    """Pin eligible declarations to the exact installed defaults catalogue and composite."""
    from .native_functions import blocked_function, metadata_text, parse_catalogue
    from .vendor_errata import default_firewall

    raw = (Path(surpac_share_dir) / 'etc/sysdefaults.ssi').read_bytes()
    catalogue = parse_catalogue(metadata_text(raw))
    evidence_ref = f'sysdefaults.ssi@sha256:{hashlib.sha256(raw).hexdigest()[:16]}'
    if firewall is None:
        firewall = default_firewall()
    compiler = FormCompiler(forms_dir)
    commands_by_form = {}
    for command, forms in catalogue.items():
        for form_id in forms:
            commands_by_form.setdefault(form_id, set()).add(command)

    associations = []
    for form_id, commands in sorted(commands_by_form.items()):
        if len(commands) != 1:
            continue
        command = next(iter(commands))
        if (blocked_function(command) or _BLAST_DESIGN.search(command)
                or firewall.match('native.function_open@1', {'function_name': command})):
            continue
        # parse_catalogue yields the frmNNN registry context for NNN.tcl.
        document_id = f'Forms/{form_id[3:]}.tcl'
        try:
            document = compiler.compile(document_id)
        except (OSError, ValueError):
            continue
        matches = [form for form in document['forms'] if form['form_id'] == form_id]
        if (len(matches) == 1 and matches[0]['tier'] is FormTier.VALIDATABLE
                and _unattended_eligible(matches[0], document['issues'])):
            associations.append(FormAssociation(document_id, form_id, command, document['composite_sha256'],
                                                evidence_ref))
    return tuple(associations)


def validate_form(form, values):
    """Validate supplied values against the literal subset, with dependency feedback."""
    if not isinstance(values, dict) or form['tier'] == FormTier.DISCOVERABLE:
        raise ValueError('Select a validatable declaration and a field-value object')
    fields, tables = form['fields'], form['tables']
    issues = []

    def validate(metadata, candidate, prefix, outer):
        context = dict(outer, **{key: item['default'] for key, item in metadata.items() if item.get('default') is not None})
        context.update(candidate)
        for key, value in candidate.items():
            label = prefix + key
            if key not in metadata:
                issues.append(dict(field=label, code='UNKNOWN_FIELD'))
                continue
            item = metadata[key]
            active = [None if not ast else evaluate_dependency(ast, context) for ast in item.get('active_when', ())]
            if False in active or None in active:
                issues.append(dict(field=label, code='INACTIVE_FIELD' if False in active else 'UNRESOLVED_DEPENDENCY'))
                continue
            if value is None or not _value_matches(item, value):
                issues.append(dict(field=label, code='INVALID_VALUE'))
        return context

    context = validate(fields, {k: v for k, v in values.items() if k not in tables}, '', {})
    for key in values.keys() & tables.keys():
        rows, table = values[key], tables[key]
        if not isinstance(rows, list) or len(rows) > 10_000 or any(not isinstance(row, dict) for row in rows):
            issues.append(dict(field=key, code='INVALID_TABLE'))
            continue
        for index, row in enumerate(rows):
            validate(table['columns'], row, f'{key}.{index}.', context)
    return dict(valid=not issues, issues=issues)


def _value_matches(item, value):
    if type(value) not in (str, bool, int, float) or isinstance(value, float) and not math.isfinite(value):
        return False
    if item.get('values') and value not in item['values']:
        return False
    width = item.get('max_length')
    if type(width) is int and len(str(value)) > width:
        return False
    form = str(item.get('format', '')).casefold()
    if form in ('int', 'integer') and type(value) is not int:
        return False
    low, high = item.get('low_bound'), item.get('high_bound')
    if form in ('double', 'float', 'real') or type(low) in (int, float) or type(high) in (int, float):
        if type(value) not in (int, float):
            return False
        if type(low) in (int, float) and value < low or type(high) in (int, float) and value > high:
            return False
    return item['kind'] != 'file' or type(value) is str


class FormObservationCache:
    """Project-local in-memory observations. Reads never interact with a form."""

    def __init__(self, project_root, *, max_entries=128):
        if type(max_entries) is not int or max_entries < 1:
            raise ValueError('A positive observation cache bound is required')
        self.project_root = Path(project_root).resolve()
        self._entries = OrderedDict()
        self._max_entries = max_entries
        self._lock = Lock()

    def remember(self, composite_sha256, observation):
        if (not isinstance(composite_sha256, str) or not re.fullmatch(r'[a-f0-9]{64}', composite_sha256)
                or not isinstance(observation, dict) or observation.get('composite_sha256') != composite_sha256):
            raise ValueError('Observation must carry its exact compiled form SHA-256')
        encoded = json.dumps(observation, allow_nan=False)
        if len(encoded.encode()) > 256 * 1024:
            raise ValueError('Runtime observation exceeds the cache entry bound')
        with self._lock:
            self._entries[composite_sha256] = encoded
            self._entries.move_to_end(composite_sha256)
            if len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    def get(self, composite_sha256):
        with self._lock:
            value = self._entries.get(composite_sha256)
        return json.loads(value) if value is not None else None
