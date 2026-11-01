"""Literal GuidoApp discovery from installed vendor scripts; never execute them."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import re

from .native_functions import blocked_function, literal

APP = re.compile(r'^\s*GuidoApp\s+([A-Za-z_][A-Za-z0-9_]*)\s+"([A-Za-z0-9 _-]{1,120})"\s*$', re.M)
NAME = re.compile(r'^[A-Za-z_][A-Za-z0-9_]{0,79}$')


def declarations(text):
    """Recognize only literal app names and scalar or one-index setParam keys."""
    output = []
    for match in APP.finditer(text):
        variable, function = match.groups()
        if blocked_function(function):
            continue
        names = {}
        pattern = re.compile(r'^\s*\$' + re.escape(variable) +
            r'\s+setParam\s+(?:"([A-Za-z_][A-Za-z0-9_]*)(\(\$[A-Za-z_][A-Za-z0-9_]*\))?"|([A-Za-z_][A-Za-z0-9_]*))(?=\s)', re.M)
        # The same Tcl variable can be reused for another application later.
        next_app = re.search(r'^\s*GuidoApp\s+' + re.escape(variable) + r'\s+', text[match.end():], re.M)
        end = match.end() + next_app.start() if next_app else len(text)
        for field in pattern.finditer(text, match.end(), end):
            name = field[1] or field[3]
            if not NAME.fullmatch(name):
                continue
            kind = 'indexed' if field[2] else 'scalar'
            if name in names and names[name]['kind'] != kind:
                raise ValueError('Conflicting installed application parameter declarations')
            names[name] = dict(kind=kind, line=text.count('\n', 0, field.start()) + 1)
        counts = {}
        region = text[match.end():end]
        count_pattern = re.compile(r'\$' + re.escape(variable) +
            r'\s+setParam\s+"?([A-Za-z_][A-Za-z0-9_]*)"?\s+\$([A-Za-z_][A-Za-z0-9_]*)\s*\r?\n'
            r'for\s+\{set\s+([A-Za-z_][A-Za-z0-9_]*)\s+0\}\s+\{\$\3\s*<\s*\$\2\}'
            r'\s+\{incr\s+\3\}\s+\{(?P<body>.*?)\r?\n\}', re.S)
        for counted in count_pattern.finditer(region):
            fields = re.findall(r'\$' + re.escape(variable) +
                r'\s+setParam\s+"([A-Za-z_][A-Za-z0-9_]*)\(\$' + re.escape(counted[3]) + r'\)"', counted['body'])
            if fields:
                counts[counted[1]] = fields
        output.append(dict(function_name=function, variable=variable, parameters=names, count_fields=counts,
            line=text.count('\n', 0, match.start()) + 1,
            requires_database=bool(re.search(r'\b(?:SurveyDatabase|GeologyDatabase|CHECK SURVEY DATABASE EXISTS)\b', text))))
    return output


def script_path(root, relative):
    root = Path(root).resolve()
    if (not isinstance(relative, str) or len(relative) > 512 or '\\' in relative
            or not re.fullmatch(r'[A-Za-z0-9_./-]+\.tcl', relative)
            or any(part in {'', '.', '..'} for part in relative.split('/'))):
        raise ValueError('Use the exact installed relative Tcl script returned by app_catalog')
    path = (root / relative).resolve(strict=True)
    if not path.is_relative_to(root) or path.stat().st_size > 2 * 1024**2:
        raise ValueError('Installed application source escapes its bounded script root')
    return path


def catalogue(script_root, query='', limit=8):
    results = []
    for path in sorted(Path(script_root).rglob('*.tcl')):
        if path.stat().st_size > 2 * 1024**2:
            continue
        raw = path.read_bytes()
        text = raw.decode('utf8', errors='replace')
        for spec in declarations(text):
            if query.casefold() not in (spec['function_name']+' '+path.name).casefold():
                continue
            results.append(dict(spec, script=path.relative_to(script_root).as_posix(),
                source_sha256=hashlib.sha256(raw).hexdigest(),
                invocation='NATIVE_APPLICATION_LITERAL_PARAMETERS', native_execution_verified=False))
    return dict(matches=results[:limit], total_matches=len(results), truncated=len(results)>limit,
        source='Installed vendor scripts; no Tcl source is executed or distributed',
        next_action='Read the official procedure and field formats; pass the exact script, SHA, app name and declared literal parameters to app_call. Indexed values are lists expanded to name(0)..name(n-1). Saved output units are not input units: the 2020 network app accepts ddd.mmss angles here, although SNA stores radians. Paths stay inside the owned copy.')


def compile_call(spec, parameters, namespace):
    if not re.fullmatch(r'::surpac_app_[a-f0-9]{20}', namespace):
        raise ValueError('Internal application namespace is invalid')
    if not isinstance(parameters, dict) or len(parameters) > 128:
        raise ValueError('Supply at most128 declared application parameters')
    for count, fields in spec.get('count_fields', {}).items():
        if count not in parameters and not any(field in parameters for field in fields):
            continue
        value = parameters.get(count)
        if type(value) is not int or not 0 <= value <= 500:
            raise ValueError(f'{count} requires an integer count in0..500')
        if any(not isinstance(parameters.get(field, []), list)
               or len(parameters.get(field, [])) != value for field in fields):
            raise ValueError(f'Indexed fields must match their declared count {count}')
    fields, cells = [], 0
    for name, value in parameters.items():
        field = spec['parameters'].get(name)
        if field is None:
            raise ValueError(f'Application parameter {name!r} is not declared by the pinned vendor source')
        values = value if field['kind'] == 'indexed' else [value]
        if not isinstance(values, list) or len(values) > 500:
            raise ValueError('An indexed application parameter requires a list of at most500 scalar values')
        encoded = []
        for item in values:
            if (type(item) not in (str, int, float, bool)
                    or isinstance(item, float) and not math.isfinite(item)
                    or isinstance(item, str) and ('\0' in item or len(item.encode('utf8')) > 4096)):
                raise ValueError('Application values must be bounded finite literal scalars')
            rendered = 'true' if item is True else 'false' if item is False else str(item)
            # Native DataBuffer grammar; this is data inside ONE encoded Tcl
            # argument, never a command, substitution or evaluated expression.
            encoded.append(json.dumps(rendered, ensure_ascii=True))
            cells += 1
        fields.append(name + '=' + ('{' + ','.join(encoded) + '}'
                                   if field['kind'] == 'indexed' else encoded[0]))
    if cells > 15000:
        raise ValueError('Split application calls above15000 parameter cells')
    body = '\n'.join(['_error="display"', '_missing="display"', *fields])
    if len(body.encode('ascii')) > 2 * 1024**2:
        raise ValueError('Split application calls above2MiB')
    return ('namespace eval ' + namespace + ' {\nSclFunction ' + literal(spec['function_name']) +
            ' ' + literal(body) + '\n}')


def compile_native_call(spec, parameters, namespace):
    """Call the source-declared native app through the existing SCL channel.

    GuidoApp belongs to client-side Jacl. Nesting its blocking invoke inside
    SclRun can stall the Java event thread. The native application also accepts
    the same scalar/vector data through SclFunction; use that route and the
    existing independent native receipt. No GUI carrier, second authenticated
    connection or vendor script execution is needed.
    """
    return compile_call(spec, parameters, namespace)
