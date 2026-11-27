"""Typed, bounded dataflow for surpac-mining-ir/v2.1."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
import hashlib
import json
import math
import os
from pathlib import Path
import re
from secrets import token_urlsafe
from tempfile import TemporaryDirectory
from threading import Event, Lock
import time
from types import MappingProxyType
from typing import Protocol

from .diagnostics import OperationRejected


SCHEMA = 'surpac-mining-ir/v2.1'
STR_SCOPE, BLOCK_SCOPE, SCL_SCOPE = 'str_work_copy', 'block_model', 'scl_recipe'
QUERY, SET_DESC, MIDPOINT, BLOCK_SCAN, SCL_STEP = (
    'str.query_segments@1', 'str.segment.set_desc@1', 'str.insert_midpoint@1', 'block.filter_scan@1', 'native.scl_step@1')
OPS = {
    QUERY: ({'target': STR_SCOPE}, 'selection', 'read_str'),
    SET_DESC: ({'segment': 'segment', 'field': 'description_field', 'value': 'description'}, 'geometry_object', 'write_str_copy'),
    MIDPOINT: ({'segment': 'segment', 'edge_index': 'index'}, 'geometry_object', 'write_str_copy'),
    BLOCK_SCAN: ({'target': BLOCK_SCOPE}, 'block_summary', 'read_blocks'),
    SCL_STEP: ({'target': SCL_SCOPE}, 'native_object', 'native_scl'),
}
_SCOPES = {STR_SCOPE: {QUERY, SET_DESC, MIDPOINT}, BLOCK_SCOPE: {BLOCK_SCAN}, SCL_SCOPE: {SCL_STEP}}
_FIELDS = {
    'segment': {'string_id', 'segment_index', 'point_count'},
    'geometry_object': {'string_id', 'segment_index', 'point_count'},
    'block_summary': {'count', 'batches'},
    'native_object': {'count'},
}
_LIMITS = dict(max_native_calls=(0, 50_000), max_return_bytes=(1, 1_048_576),
               per_call_timeout_sec=(0.001, 300), max_wall_sec=(0.001, 3600))
_IDENT = re.compile(r'[A-Za-z_][A-Za-z0-9_]{0,63}')
_TOKEN = re.compile(r'[A-Za-z0-9_-]{43}')
_REDUCERS = {'count', 'min', 'max', 'sum', 'mean', 'distinct_count'}
MAX_ITEMS = 10_000
_MAX_EXPANDED_STEPS = 100_000
_MAX_SERIAL_INT = (1 << 53) - 1
BLOCK_OPTIONS = {'bounds', 'where'}


def _reject(cause, code='SURPAC_E422_MINING_IR'):
    return OperationRejected(code, cause)


def _json(value):
    return json.dumps(value, ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(',', ':')).encode()


@dataclass(frozen=True)
class CapabilityHandle:
    token: str = field(repr=False)
    principal: str
    workspace_generation: int
    scope: str
    allowed_ops: frozenset[str]
    expires_at: float


@dataclass(frozen=True)
class BoundCapability:
    handle: CapabilityHandle
    resource: object = field(repr=False)


class CapabilityAuthority:
    """Per-service opaque handles with server-held object bindings."""

    def __init__(self, *, clock=time.time):
        self._clock, self._lock = clock, Lock()
        self._issued = {}

    def issue(self, *, principal, workspace_generation, scope, allowed_ops, resource, ttl_sec=600):
        allowed_ops = frozenset(allowed_ops)
        if (not isinstance(principal, str) or not principal or type(workspace_generation) is not int
                or workspace_generation < 0 or scope not in _SCOPES or not allowed_ops
                or not allowed_ops <= _SCOPES[scope] or resource is None
                or type(ttl_sec) not in (float, int) or not math.isfinite(ttl_sec) or not 0 < ttl_sec <= 3600):
            raise ValueError('Invalid mining capability grant')
        with self._lock:
            now = self._clock()
            self._issued = {token: bound for token, bound in self._issued.items() if bound.handle.expires_at > now}
            if len(self._issued) >= 4096:
                raise _reject('The active mining capability limit was reached.', 'SURPAC_E429_MINING_CAPABILITY')
            handle = CapabilityHandle(token_urlsafe(32), principal, workspace_generation, scope, allowed_ops, now + ttl_sec)
            self._issued[handle.token] = BoundCapability(handle, resource)
            return handle

    def resolve(self, token, *, principal, workspace_generation, scope, op_id):
        with self._lock:
            bound = self._issued.get(token) if isinstance(token, str) else None
            if bound is not None:
                grant = bound.handle
                if (grant.principal == principal and grant.workspace_generation == workspace_generation
                        and grant.scope == scope and op_id in grant.allowed_ops and grant.expires_at > self._clock()):
                    return bound
        raise _reject('The selected operation needs a current capability for this principal, scope and generation.',
                      'SURPAC_E403_MINING_CAPABILITY')


class Truth(StrEnum):
    TRUE = 'TRUE'
    FALSE = 'FALSE'
    UNKNOWN = 'UNKNOWN'


@dataclass(frozen=True)
class _Type:
    kind: str
    capability: str | None = None


@dataclass(frozen=True)
class SegmentRef:
    capability: BoundCapability = field(repr=False)
    string_id: int
    segment_index: int
    point_count: int


@dataclass(frozen=True)
class OperationObject:
    """An operated object observed by the trusted execution backend."""

    fields: dict


@dataclass(frozen=True)
class CompiledIR:
    steps: tuple[Mapping, ...] = field(repr=False)
    capabilities: Mapping = field(repr=False)
    budgets: Mapping
    principal: str
    workspace_generation: int
    dry_run: bool
    sha256: str
    effects: tuple[str, ...]
    calls: int
    expanded_steps: int
    return_bound: int

    def effect_plan(self):
        return dict(schema=SCHEMA, dry_run=True, plan_sha256=self.sha256, workspace_generation=self.workspace_generation,
                    possible_effects=list(self.effects), max_native_calls=self.calls, max_steps=self.expanded_steps,
                    max_return_bytes=self.return_bound, per_call_timeout_sec=self.budgets['per_call_timeout_sec'],
                    max_wall_sec=self.budgets['max_wall_sec'])


def _keys(value, required, optional=()):
    if not isinstance(value, dict) or not set(required) <= value.keys() or value.keys() - set(required) - set(optional):
        raise _reject('Mining IR node has missing or unsupported fields.')


def _freeze(value):
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(map(_freeze, value))
    return value


def _scalar(value):
    if value is None or type(value) is bool:
        return True
    if type(value) is int:
        return abs(value) <= _MAX_SERIAL_INT
    if type(value) is float:
        return math.isfinite(value)
    return type(value) is str and len(value) <= 512


def _value_type(value, env):
    if isinstance(value, dict):
        _keys(value, {'ref'})
        ref = value['ref']
        if type(ref) is not str:
            raise _reject('Select a typed reference name.')
        name, dot, member = ref.partition('.')
        if name not in env or dot and member not in _FIELDS.get(env[name].kind, ()):
            raise _reject('Reference is not declared in this scope or field schema.')
        return _Type('number') if dot else env[name]
    if not _scalar(value):
        raise _reject('Use a bounded finite data literal or a typed reference.')
    return _Type({str: 'text', int: 'integer', float: 'number', bool: 'boolean', type(None): 'null'}[type(value)])


def _predicate(node, env, depth=0):
    if depth > 16:
        raise _reject('Condition exceeds 16 levels.')
    if type(node) is str and node in Truth._value2member_map_:
        return
    if not isinstance(node, dict) or len(node) != 1:
        raise _reject('Use TRUE, FALSE, UNKNOWN or a typed predicate.')
    op, args = next(iter(node.items()))
    if op == 'not':
        _predicate(args, env, depth + 1)
    elif op in {'all', 'any'} and isinstance(args, list) and 1 <= len(args) <= 32:
        for item in args:
            _predicate(item, env, depth + 1)
    elif op in {'eq', 'ne', 'lt', 'le', 'gt', 'ge'} and isinstance(args, list) and len(args) == 2:
        types = [_value_type(value, env).kind for value in args]
        if any(kind not in ('number', 'integer', 'text', 'null', 'boolean') for kind in types):
            raise _reject('Comparison operands must be scalar data.')
    else:
        raise _reject('Unknown or malformed predicate.')


def compile_ir(document, authority, *, principal, workspace_generation):
    """Check all reachable paths before any workspace or native action."""
    _keys(document, {'schema', 'steps', 'budgets'}, {'capabilities', 'dry_run'})
    if document['schema'] != SCHEMA or type(document.get('dry_run', False)) is not bool:
        raise _reject('Select surpac-mining-ir/v2.1 and a Boolean dry_run.')
    try:
        raw = _json(document)
    except (ValueError, OverflowError, RecursionError, TypeError):
        raise _reject('Mining IR must contain bounded finite JSON values.') from None
    if len(raw) > 512 * 1024:
        raise _reject('Mining IR source exceeds 512 KiB.')
    document = json.loads(raw)
    budgets, tokens = document['budgets'], document.get('capabilities', {})
    _keys(budgets, _LIMITS)
    for name, (minimum, maximum) in _LIMITS.items():
        value = budgets[name]
        if type(value) not in ((int,) if name in ('max_native_calls', 'max_return_bytes') else (int, float)) or not minimum <= value <= maximum:
            raise _reject(f'{name} is outside its supported bounds.')
    if not isinstance(tokens, dict) or len(tokens) > 16 or any(
            not _IDENT.fullmatch(key) or type(value) is not str or not _TOKEN.fullmatch(value) for key, value in tokens.items()):
        raise _reject('Use named, service-issued capability tokens.')
    metrics, reducers, effects, written_targets = {}, {}, set(), set()
    syntax_nodes = 0

    def authorize(alias, scope, op):
        return authority.resolve(tokens.get(alias), principal=principal, workspace_generation=workspace_generation,
                                 scope=scope, op_id=op)

    def walk(steps, env, depth=0, inside_branch=False):
        nonlocal syntax_nodes
        if not isinstance(steps, list) or depth > 16:
            raise _reject('Use bounded ordered lists of mining IR steps.')
        total, calls = 0, 0
        for step in steps:
            syntax_nodes += 1
            if syntax_nodes > 1000 or not isinstance(step, dict):
                raise _reject('Use at most 1000 static mining IR steps.')
            total += 1
            if 'call' in step:
                _keys(step, {'call', 'args', 'as'})
                op = step['call']
                if type(op) is not str or op not in OPS:
                    raise _reject('Select a literal, supported versioned operation ID.')
                inputs, output, effect = OPS[op]
                effects.add(effect)
                args, binding = step['args'], None
                _keys(args, inputs, BLOCK_OPTIONS if op == BLOCK_SCAN else ())
                if op == BLOCK_SCAN:
                    _check_block_options(args)
                for name, expected in inputs.items():
                    value = args[name]
                    if expected in _SCOPES:
                        _keys(value, {'capability'})
                        binding = value['capability']
                        if type(binding) is not str:
                            raise _reject('Select a declared capability name.')
                        authorize(binding, expected, op)
                    else:
                        typed = _value_type(value, env)
                        if expected == 'segment' and typed.kind == expected:
                            authorize(typed.capability, STR_SCOPE, op)
                            written_targets.add(typed.capability)
                        elif expected == 'description' and typed.kind == 'text' and not any(c in value for c in '\0\r\n'):
                            pass
                        elif expected in ('description_field', 'index') and typed.kind in ('integer', 'number'):
                            if not isinstance(value, dict) and not _valid_index(expected, value):
                                raise _reject('Description field or edge index is outside its range.')
                        else:
                            raise _reject('Mining operation argument has the wrong control or data type.')
                _bind(env, step['as'], _Type(output, binding))
                calls += 1
            elif 'for_each' in step:
                _keys(step, {'for_each', 'as', 'order_by', 'max_items', 'steps'})
                name, order, limit = step['for_each'], step['order_by'], step['max_items']
                if (type(name) is not str or name not in env or env[name].kind != 'selection'
                        or not isinstance(order, list) or any(type(key) is not str for key in order)
                        or not {'string_id', 'segment_index'} <= set(order) <= _FIELDS['segment']
                        or len(order) != len(set(order)) or type(limit) is not int or not 1 <= limit <= MAX_ITEMS
                        or not step['steps']):
                    raise _reject('for_each requires a frozen selection, unique explicit order and max_items in 1..10000.')
                child = env.copy()
                _bind(child, step['as'], _Type('segment', env[name].capability))
                body_steps, body_calls = walk(step['steps'], child, depth + 1, inside_branch)
                total += limit * body_steps
                calls += limit * body_calls
            elif 'when' in step:
                _keys(step, {'when', 'on_unknown', 'then'}, {'else'})
                if step['on_unknown'] not in ('skip', 'abort'):
                    raise _reject('when requires an explicit on_unknown skip or abort policy.')
                _predicate(step['when'], env)
                yes = walk(step['then'], env.copy(), depth + 1, True)
                no = walk(step.get('else', []), env.copy(), depth + 1, True)
                total += max(yes[0], no[0])
                calls += max(yes[1], no[1])
            elif 'emit_metric' in step:
                _keys(step, {'emit_metric', 'object'})
                kind = _value_type(step['object'], env).kind
                if not inside_branch or kind != 'geometry_object':
                    raise _reject('emit_metric must reference an actual operation object inside a when branch.')
                _declare(metrics, step['emit_metric'], kind)
            elif 'aggregate' in step:
                _keys(step, {'aggregate', 'reducer'}, {'value'})
                reducer = step['reducer']
                if type(reducer) is not str or reducer not in _REDUCERS or reducer != 'count' and 'value' not in step:
                    raise _reject('Select a documented reducer and required value.')
                kind = _value_type(step.get('value'), env).kind
                allowed = ('null', 'number', 'integer', 'text', 'boolean') if reducer in ('count', 'distinct_count') else ('null', 'number', 'integer')
                if kind not in allowed:
                    raise _reject('Reducer value has the wrong scalar type.')
                _declare(reducers, step['aggregate'], reducer)
            else:
                raise _reject('Unknown statement. Only bounded loops and typed calls are supported.')
        return total, calls

    total, calls = walk(document['steps'], {})
    if total > _MAX_EXPANDED_STEPS or calls > budgets['max_native_calls']:
        raise _reject('Worst-case mining IR execution exceeds its static step or call budget.', 'SURPAC_E422_MINING_BUDGET')
    sample = dict(schema=SCHEMA, status='COMPLETED', native_calls=_MAX_EXPANDED_STEPS,
                  metrics={key: dict(count=_MAX_EXPANDED_STEPS, last_object={name: _MAX_SERIAL_INT for name in _FIELDS[kind]})
                           for key, kind in metrics.items()}, aggregates={key: -1.7976931348623157e308 for key in reducers},
                  artifacts=[dict(path='runs/mining-ir/' + '0' * 32 + '/16.str', sha256='0' * 64, bytes=_MAX_SERIAL_INT)
                             for _ in written_targets])
    return_bound = len(_json(sample))
    if return_bound > budgets['max_return_bytes']:
        raise _reject('Mining IR static summary exceeds max_return_bytes.', 'SURPAC_E422_MINING_BUDGET')
    digest_source = {key: val for key, val in document.items() if key != 'dry_run'}
    compiled = CompiledIR(_freeze(document['steps']), _freeze(tokens), _freeze(budgets), principal, workspace_generation,
                          document.get('dry_run', False), hashlib.sha256(_json(digest_source)).hexdigest(),
                          tuple(sorted(effects)), calls, total, return_bound)
    if compiled.dry_run and len(_json(compiled.effect_plan())) > budgets['max_return_bytes']:
        raise _reject('Mining IR static effect plan exceeds max_return_bytes.', 'SURPAC_E422_MINING_BUDGET')
    return compiled


def _bind(env, name, typed):
    if not isinstance(name, str) or not _IDENT.fullmatch(name) or name in env:
        raise _reject('Use a unique static binding name in each scope.')
    env[name] = typed


def _declare(mapping, name, kind):
    if not isinstance(name, str) or not _IDENT.fullmatch(name) or mapping.get(name, kind) != kind:
        raise _reject('Summary names must be static and keep the same reducer or object type.')
    mapping[name] = kind


def _check_block_options(args):
    from .sidecar_blockmodel import xyz_bounds

    if 'bounds' in args:
        try:
            xyz_bounds(args['bounds'])
        except ValueError as error:
            raise _reject('Use finite ordered world XYZ bounds.') from error
    if 'where' in args:
        where = args['where']
        _keys(where, {'field', 'op', 'value'})
        if (not isinstance(where['field'], str) or not _IDENT.fullmatch(where['field'])
                or where['op'] not in ('eq', 'ne', 'lt', 'le', 'gt', 'ge') or not _scalar(where['value'])):
            raise _reject('Use a literal field comparison for the block predicate.')


def _valid_index(kind, value):
    return type(value) is int and (1 <= value <= 100 if kind == 'description_field' else 0 <= value <= _MAX_SERIAL_INT)


def _value(value, env):
    if not isinstance(value, Mapping):
        return value
    name, dot, key = value['ref'].partition('.')
    source = env[name]
    if not dot:
        return source
    if isinstance(source, SegmentRef):
        return getattr(source, key)
    return source.fields.get(key) if isinstance(source, OperationObject) else source.get(key)


def _test(node, env):
    if isinstance(node, str):
        return Truth(node)
    op, args = next(iter(node.items()))
    if op == 'not':
        result = _test(args, env)
        return {Truth.TRUE: Truth.FALSE, Truth.FALSE: Truth.TRUE, Truth.UNKNOWN: Truth.UNKNOWN}[result]
    if op in ('all', 'any'):
        decisive = Truth.FALSE if op == 'all' else Truth.TRUE
        unknown = False
        for child in args:
            value = _test(child, env)
            if value == decisive:
                return decisive
            unknown |= value == Truth.UNKNOWN
        return Truth.UNKNOWN if unknown else Truth.TRUE if op == 'all' else Truth.FALSE
    a, b = (_value(value, env) for value in args)
    if a is None or b is None or type(a) is not type(b) and not (type(a) in (int, float) and type(b) in (int, float)):
        return Truth.UNKNOWN
    return Truth.TRUE if _compare(op, a, b) else Truth.FALSE


def _compare(op, a, b):
    comparisons = {'eq': lambda: a == b, 'ne': lambda: a != b, 'lt': lambda: a < b,
                   'le': lambda: a <= b, 'gt': lambda: a > b, 'ge': lambda: a >= b}
    return comparisons[op]()


class _Reducer:
    def __init__(self, kind):
        self.kind, self.count, self.value = kind, 0, None
        self.distinct = set() if kind == 'distinct_count' else None

    def add(self, value):
        if value is None:
            return
        self.count += 1
        if self.kind == 'distinct_count':
            self.distinct.add((type(value), value))
            if len(self.distinct) > MAX_ITEMS:
                raise _reject('Distinct reducer exceeded 10000 distinct values.', 'SURPAC_E422_MINING_BUDGET')
        elif self.kind != 'count':
            if self.kind == 'mean':
                if self.value is None:
                    self.value = value
                else:
                    delta = value - self.value
                    self.value += (delta / self.count if math.isfinite(delta)
                                   else value / self.count - self.value / self.count)
            elif self.value is None:
                self.value = value
            elif self.kind == 'sum':
                self.value += value
            elif self.kind == 'min':
                self.value = min(self.value, value)
            else:
                self.value = max(self.value, value)
            if not math.isfinite(self.value):
                raise _reject('Reducer overflowed the finite numeric range.', 'SURPAC_E422_MINING_REDUCER')

    def finish(self):
        if self.kind == 'count':
            return self.count
        return len(self.distinct) if self.kind == 'distinct_count' else self.value


class MiningBackend(Protocol):
    """An invocation must yield control for the watchdog or use an isolated worker.

    Local changes are staged until publish. Other effects are reported as
    uncertain if they have started and an invocation cannot be verified.
    """

    external_ops: frozenset[str]

    async def invoke(self, op_id, args, *, deadline, ordinal): ...
    async def prepare(self, *, deadline): ...
    def publish(self): ...
    def abort(self): ...


class IRExecutionError(OperationRejected):
    def __init__(self, code, cause, *, uncertain=False):
        super().__init__(code, cause)
        self.uncertain = uncertain


def _discard_task(task):
    if not task.cancelled():
        task.exception()


async def _watch(awaitable, deadline):
    task = asyncio.ensure_future(awaitable)
    try:
        done, _ = await asyncio.wait((task,), timeout=max(0, deadline - time.monotonic()))
        if not done or time.monotonic() > deadline:
            raise _reject('Mining IR exceeded its per-call or wall timeout.', 'SURPAC_E408_MINING_TIMEOUT')
        return task.result()
    finally:
        if not task.done():
            task.cancel()
        task.add_done_callback(_discard_task)


async def execute_ir(compiled, authority, backend=None):
    if compiled.dry_run:
        return compiled.effect_plan()
    if backend is None:
        raise ValueError('Supply a mining IR backend for a live plan')
    deadline = time.monotonic() + compiled.budgets['max_wall_sec']
    calls, steps, external = 0, 0, False
    metrics, reducers = {}, {}

    def resolve(token, scope, op):
        return authority.resolve(token, principal=compiled.principal, workspace_generation=compiled.workspace_generation,
                                 scope=scope, op_id=op)

    async def walk(program, env):
        nonlocal calls, steps, external
        for step in program:
            steps += 1
            if time.monotonic() >= deadline or steps > compiled.expanded_steps:
                raise _reject('Mining IR exceeded its wall or instruction budget.', 'SURPAC_E408_MINING_TIMEOUT')
            if 'call' in step:
                op, supplied = step['call'], step['args']
                args = {}
                for key, kind in OPS[op][0].items():
                    value = supplied[key]
                    if kind in _SCOPES:
                        args[key] = resolve(compiled.capabilities[value['capability']], kind, op)
                    else:
                        value = _value(value, env)
                        if kind == 'segment':
                            resolve(value.capability.handle.token, STR_SCOPE, op)
                        if kind in ('index', 'description_field') and not _valid_index(kind, value):
                            raise _reject('Computed description field or edge index is outside its range.')
                        args[key] = value
                if op == BLOCK_SCAN:
                    args.update({key: supplied[key] for key in BLOCK_OPTIONS & supplied.keys()})
                calls += 1
                if calls > compiled.calls:
                    raise _reject('Mining IR exceeded the native call budget.', 'SURPAC_E422_MINING_BUDGET')
                call_deadline = min(deadline, time.monotonic() + compiled.budgets['per_call_timeout_sec'])
                external |= op in backend.external_ops
                returned = await _watch(backend.invoke(op, args, deadline=call_deadline, ordinal=calls), call_deadline)
                env[step['as']] = _checked_result(OPS[op][1], returned, args)
            elif 'for_each' in step:
                items = env[step['for_each']]
                if len(items) > step['max_items']:
                    raise _reject('Frozen selection exceeds the for_each bound.', 'SURPAC_E422_MINING_CARDINALITY')
                order = step['order_by']
                ordered = sorted(items, key=lambda item: tuple(getattr(item, key) for key in order))
                for item in ordered:
                    await walk(step['steps'], dict(env, **{step['as']: item}))
            elif 'when' in step:
                condition = _test(step['when'], env)
                if condition == Truth.UNKNOWN and step['on_unknown'] == 'abort':
                    raise _reject('A mining IR condition is UNKNOWN.', 'SURPAC_E412_MINING_UNKNOWN')
                if condition != Truth.UNKNOWN:
                    await walk(step['then'] if condition == Truth.TRUE else step.get('else', []), env.copy())
            elif 'emit_metric' in step:
                name = step['emit_metric']
                item = metrics.setdefault(name, dict(count=0))
                item['count'] += 1
                item['last_object'] = dict(_value(step['object'], env).fields)
            else:
                reducer = reducers.get(step['aggregate'])
                if reducer is None:
                    reducer = reducers[step['aggregate']] = _Reducer(step['reducer'])
                reducer.add(_value(step['value'], env) if 'value' in step else True)

    try:
        await walk(compiled.steps, {})
        artifacts = await _watch(backend.prepare(deadline=deadline), deadline)
        result = dict(schema=SCHEMA, status='COMPLETED', native_calls=calls, metrics=metrics,
                      aggregates={key: value.finish() for key, value in reducers.items()}, artifacts=artifacts)
        if len(_json(result)) > compiled.budgets['max_return_bytes']:
            raise _reject('Mining IR result exceeds max_return_bytes.', 'SURPAC_E422_MINING_BUDGET')
        if time.monotonic() >= deadline:
            raise _reject('Mining IR reached max_wall_sec before publication.', 'SURPAC_E408_MINING_TIMEOUT')
        backend.publish()
    except asyncio.CancelledError:
        backend.abort()
        raise
    except OperationRejected as error:
        backend.abort()
        raise IRExecutionError(error.code, error.cause, uncertain=external) from error
    except Exception as error:
        backend.abort()
        raise IRExecutionError('SURPAC_E422_MINING_RUNTIME', 'A mining data source or backend result failed verification.',
                               uncertain=external) from error
    return result


def _checked_result(kind, returned, args):
    if kind == 'selection':
        if not isinstance(returned, tuple) or len(returned) > MAX_ITEMS:
            raise _reject('Backend selection is mutable or exceeds 10000 items.', 'SURPAC_E422_MINING_CARDINALITY')
        seen = set()
        for item in returned:
            if not isinstance(item, SegmentRef) or item.capability is not args['target']:
                raise _reject('Backend segment did not originate in the selected capability.')
            values = item.string_id, item.segment_index, item.point_count
            if not all(_valid_index('index', val) for val in values) or not item.string_id or not item.point_count or values[:2] in seen:
                raise _reject('Backend returned an invalid or duplicate segment identity.')
            seen.add(values[:2])
        return returned
    fields = returned.fields if isinstance(returned, OperationObject) else returned
    if not isinstance(fields, dict) or fields.keys() != _FIELDS[kind] or any(not _valid_index('index', val) for val in fields.values()):
        raise _reject('Backend returned fields outside the registered operation result.')
    if kind == 'geometry_object':
        segment = args['segment']
        if (fields['string_id'], fields['segment_index']) != (segment.string_id, segment.segment_index) or not fields['point_count']:
            raise _reject('Backend result does not identify the operated segment.')
    return dict(fields) if kind == 'block_summary' else OperationObject(dict(fields))


@dataclass
class _StringCopy:
    header: tuple[str, str]
    groups: dict
    dirty: bool = False


class LocalMiningBackend:
    """Edit real staged STR data in memory and publish a new operation copy."""

    external_ops = frozenset({SCL_STEP})

    def __init__(self, root, operation_id, *, scl_runner=None):
        if not re.fullmatch(r'[0-9a-f]{32}', operation_id):
            raise ValueError('Use the original ledger operation ID')
        self.root = Path(root).resolve()
        self.operation_id, self.scl_runner = operation_id, scl_runner
        self._string_copies = {}
        self._temporary = self._destination = None
        self._staging_lock = Lock()
        self._aborted = Event()

    @staticmethod
    def _load_string(artifact):
        from .session_commands import parse_native_string

        if artifact.identity[2] > 16 * 1024**2:
            raise _reject('Select an STR work copy of at most 16 MiB.')
        with artifact.open_binary() as stream:
            text = stream.read(16 * 1024**2 + 1).decode('gb18030')
        lines = text.splitlines()
        groups = {}
        for row in parse_native_string(text):
            groups.setdefault((row['string_id'], row['segment_index']), []).append(row)
        return _StringCopy(tuple(lines[:2]), groups)

    async def invoke(self, op_id, args, *, deadline, ordinal):
        if op_id == QUERY:
            binding = args['target']
            asset = binding.resource
            key = binding.handle.token
            if key not in self._string_copies:
                self._string_copies[key] = await asyncio.to_thread(self._load_string, asset)
            return tuple(SegmentRef(binding, sid, index, len(points))
                         for (sid, index), points in self._string_copies[key].groups.items())
        if op_id == BLOCK_SCAN:
            return await asyncio.to_thread(self._count_blocks, args['target'].resource, deadline,
                                           args.get('bounds'), args.get('where'))
        if op_id == SCL_STEP:
            if self.scl_runner is None:
                raise _reject('The host has no guarded SCL recipe bridge.')
            return await self.scl_runner(args['target'].resource, self.operation_id, ordinal)
        segment = args['segment']
        workspace = self._string_copies[segment.capability.handle.token]
        rows = workspace.groups[(segment.string_id, segment.segment_index)]
        if op_id == SET_DESC:
            for row in rows:
                row['d' + str(args['field'])] = args['value']
        else:
            edge = args['edge_index']
            if edge >= len(rows) - 1:
                raise _reject('Midpoint edge does not exist in the selected segment.')
            first, second = rows[edge:edge + 2]
            rows.insert(edge + 1, dict(string_id=segment.string_id, segment_index=segment.segment_index,
                                       **{axis: first[axis] * 0.5 + second[axis] * 0.5 for axis in 'xyz'}))
            for index, row in enumerate(rows):
                row['point_index'] = index
        workspace.dirty = True
        return OperationObject(dict(string_id=segment.string_id, segment_index=segment.segment_index, point_count=len(rows)))

    @staticmethod
    def _count_blocks(reader, deadline, bounds, where):
        visited = 0

        def predicate(row):
            nonlocal visited
            visited += 1
            if (visited & 1023) == 0 and time.monotonic() >= deadline:
                raise _reject('Block read exceeded its deadline.', 'SURPAC_E408_MINING_TIMEOUT')
            if bounds is not None and any(not low <= row[axis] <= high for axis, low, high in zip('xyz', *bounds)):
                return False
            if where is None:
                return True
            field, op, target = where['field'], where['op'], where['value']
            if field not in row:
                raise _reject('The block filter field is absent from the pinned export.')
            value = row[field]
            if op in ('eq', 'ne') or value is not None and target is not None:
                if op in ('eq', 'ne') and type(value) is not type(target) and (
                        type(value) is bool or type(target) is bool):
                    return op == 'ne'
                return _compare(op, value, target)
            return False

        count = batches = 0
        for batch in reader.scan(filter_fn=predicate):
            if time.monotonic() >= deadline:
                raise _reject('Block read exceeded its deadline.', 'SURPAC_E408_MINING_TIMEOUT')
            count += len(batch)
            batches += 1
        return dict(count=count, batches=batches)

    async def prepare(self, *, deadline):
        selected = [copy for copy in self._string_copies.values() if copy.dirty]
        return await asyncio.to_thread(self._stage, selected, deadline) if selected else []

    def _stage(self, selected, deadline):
        from .session_commands import read_native_string, write_native_string

        def check():
            if self._aborted.is_set() or time.monotonic() >= deadline:
                raise _reject('Mining IR reached its wall limit before staging output.', 'SURPAC_E408_MINING_TIMEOUT')

        check()
        relative = Path('runs/mining-ir') / self.operation_id
        destination = self.root / relative
        if destination.resolve() != destination or destination.exists():
            raise _reject('Mining output directory is occupied or redirected.')
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = TemporaryDirectory(dir=destination.parent, prefix='.mining-ir-')
        artifacts = []
        try:
            for index, copy in enumerate(selected, start=1):
                check()
                name = f'{index}.str'
                path = Path(temporary.name) / name
                rows = [row for group in copy.groups.values() for row in group]
                write_native_string(path, rows, source_header=copy.header)
                check()
                readback = read_native_string(path)
                if len(readback) != len(rows):
                    raise ValueError('STR output readback count differs')
                for before, after in zip(rows, readback):
                    expected = {key: value for key, value in before.items() if value or not key.startswith('d')}
                    for field in ('d1', 'd2', 'd3'):
                        expected.setdefault(field, '')
                    if expected != after:
                        raise ValueError('STR output attributes or XYZ differ from the staged result')
                with path.open('rb') as stream:
                    sha256 = hashlib.file_digest(stream, 'sha256').hexdigest()
                artifacts.append(dict(path=(relative / name).as_posix(), sha256=sha256, bytes=path.stat().st_size))
            with self._staging_lock:
                check()
                self._temporary, self._destination = temporary, destination
        except BaseException:
            temporary.cleanup()
            raise
        return artifacts

    def publish(self):
        if self._temporary is not None:
            if self._destination.resolve() != self._destination or self._destination.exists():
                raise _reject('The mining output directory changed before publication.')
            os.rename(self._temporary.name, self._destination)
            self._temporary.cleanup()
            self._temporary = None

    def abort(self):
        with self._staging_lock:
            self._aborted.set()
            temporary, self._temporary = self._temporary, None
        if temporary is not None:
            temporary.cleanup()
