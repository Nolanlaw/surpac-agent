"""Versioned Surpac 2020 errata preflight for named native operations."""

from __future__ import annotations

from copy import deepcopy
from functools import lru_cache
import json
from pathlib import Path
import re

from .diagnostics import OperationRejected


DEFAULT_CATALOG = Path(__file__).resolve().parents[2] / "data" / "vendor_errata_2020.json"
NATIVE_ENTRY_POINTS = {"native.function_open@1", "native.app_call@1", "native.scl@1", "native.scl_step@1"}


def _name(value):
    return " ".join(value.upper().split()) if isinstance(value, str) else ""


class VendorErrataFirewall:
    def __init__(self, catalog_path=DEFAULT_CATALOG, *, release="2020"):
        with Path(catalog_path).open(encoding="utf-8") as stream:
            catalog = json.load(stream)
        self.release = catalog['surpac_release']
        self._rules = []
        if release == self.release:
            for entry in catalog['entries']:
                for rule in entry['rules']:
                    self._rules.append(dict(id=entry['id'], evidence=entry['evidence'], **rule))

    def describe(self, op_id):
        if op_id not in NATIVE_ENTRY_POINTS:
            return []
        scl = op_id in {"native.scl@1", "native.scl_step@1"}
        return deepcopy([rule for rule in self._rules if scl or not rule['id'].startswith('SCL_')])

    def match(self, op_id, arguments):
        if op_id not in NATIVE_ENTRY_POINTS:
            return []
        invocations = [(_name(arguments.get('function_name')), arguments)]
        for step in arguments.get('program', ()):
            if not isinstance(step, dict):
                continue
            name = _name(step.get('command', step.get('method')))
            invocations.append((name, step))
            if name == 'SCLFUNCTION' and isinstance(step.get('args'), list) and step['args']:
                command = step['args'][0]
                if isinstance(command, dict):
                    command = command.get('literal')
                if not isinstance(command, str):
                    raise OperationRejected('SURPAC_E422_VENDOR_ERRATA_TARGET',
                        'SclFunction requires a literal function name for Surpac 2020 errata preflight.',
                        remediation_steps=('Use the exact catalogued function or a server-verified SCL recipe.',))
                invocations.append((_name(command), step))
        matches = []
        for name, args in invocations:
            for rule in self._rules:
                if name not in map(_name, rule['names']):
                    continue
                if rule.get('condition') == 'lower_or_unspecified' and _proven_other_dtm_method(args):
                    continue
                match = {**rule, 'invocation': name}
                if rule['id'] == 'SCL_UPDATE_ROW_EMPTY_RETURN' and args.get('expect') not in (None, ''):
                    match['severity'] = 'BLOCK'
                if match not in matches:
                    matches.append(match)
        return deepcopy(matches)

    def preflight(self, op_id, arguments):
        matches = self.match(op_id, arguments)
        blocks = [rule for rule in matches if rule['severity'] == 'BLOCK']
        if blocks:
            first = blocks[0]
            raise OperationRejected('SURPAC_E422_VENDOR_ERRATA_BLOCK',
                f"Surpac {self.release} {first['invocation']}: {first['impact']}",
                evidence_ref=first['evidence'], remediation_steps=tuple(dict.fromkeys(
                    rule['alternative'] for rule in blocks)))
        return matches


def _proven_other_dtm_method(args):
    # Only a unique, explicit mode field can exclude the Lower case. A string
    # in an unrelated input (e.g. a model name) must never disable the rule.
    forms = args.get('forms') or {}
    if not isinstance(forms, dict):
        return False
    params = [args.get('parameters') or {}, *forms.values()]
    mode = [value for fields in params if isinstance(fields, dict) for key, value in fields.items()
            if re.fullmatch(r'method|operation|maths_type', key, re.I)]
    return len(mode) == 1 and _name(mode[0]) in {'UPPER', 'HIGHER', 'ADD', 'SUBTRACT'}


@lru_cache(maxsize=1)
def default_firewall():
    return VendorErrataFirewall()
