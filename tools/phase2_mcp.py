"""Phase 2 operation routes behind the existing core MCP surface."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
from threading import Lock

from surpac_bridge import geo_icd, mining_ir
from surpac_bridge.commit_boundary import COMMITTED, NOT_SUBMITTED, OUTCOME_UNKNOWN
from surpac_bridge.diagnostics import EnvelopeLevel, OperationRejected, make_diagnostic
from surpac_bridge.form_compiler import (
    FormAssociation, FormCompiler, FormObservationCache, discover_verified_form_associations, validate_form,
)
from surpac_bridge.operation_ledger import DispatchResult, unknown_outcome
from surpac_bridge.operation_registry import OperationSpec
from surpac_bridge.sidecar_blockmodel import (
    BlockModelReader, ImmutableArtifact, MDL_BINARY_V1_V3_V4, MDL_PROBE, NATIVE_CSV,
)
from surpac_bridge.vendor_errata import default_firewall


ISSUE = 'mining.capability.issue@1'
RUN = 'mining.ir.run@2'
FORM = 'forms.compile@1'
OBSERVATION = 'forms.observation@1'
BLOCK_HEADER = 'block.probe@1'
POINT_CLOUD = 'pointcloud.scan@1'
SNAPSHOT = 'sql.snapshot@1'
POOL = 'pool.status@1'
_PHASE2 = 'phase2'
_ID = {'type': 'string', 'pattern': r'^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$'}
_SESSION = {'type': 'string', 'pattern': r'^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$'}
_ROLE = {'type': 'string', 'pattern': r'^[a-z][a-z0-9_]{0,39}$'}
_SHA = {'type': 'string', 'pattern': r'^[a-f0-9]{64}$'}
_OBJECT = {'type': 'object'}
_STAGED = {'batch_id': _ID, 'role': _ROLE, 'expected_sha256': _SHA}
_SCL_PENDING = {'SUBMITTED', 'RUNNING', 'LAUNCHING', 'PENDING', 'INTERACTIVE', 'DISPATCHING'}


def _selection(*items):
    return {'enum': list(items)}


def _schema(properties, required):
    return dict(type='object', properties=properties, required=list(required), additionalProperties=False)


def phase2_operations():
    routes = (
        (ISSUE, 'Issue a capability token for a SHA-pinned staged STR, block CSV or verified MDL.',
         _schema({**_STAGED, 'scope': _selection(mining_ir.STR_SCOPE, mining_ir.BLOCK_SCOPE),
                  'allowed_ops': {'type': 'array', 'minItems': 1, 'maxItems': 3, 'uniqueItems': True,
                                  'items': _selection(mining_ir.QUERY, mining_ir.SET_DESC, mining_ir.MIDPOINT, mining_ir.BLOCK_SCAN)}},
                 (*_STAGED, 'scope', 'allowed_ops')), ('Issue an expiring in-memory token.',)),
        (RUN, 'Run or dry-plan a surpac-mining-ir/v2.1 document. Issue tokens via mining.capability.issue@1, pass capabilities:{alias:token}, and write call steps as {"call":op_id,"args":{"target":{"capability":alias},...},"as":"var"}.',
         _schema({'ir': _schema({'schema': {'const': mining_ir.SCHEMA}, 'steps': {'type': 'array', 'items': _OBJECT},
                                 'budgets': _schema({key: {'type': 'integer' if key in ('max_native_calls', 'max_return_bytes')
                                                          else 'number', 'minimum': minimum, 'maximum': maximum}
                                                     for key, (minimum, maximum) in mining_ir._LIMITS.items()}, mining_ir._LIMITS),
                                 'capabilities': {'type': 'object', 'additionalProperties': {'type': 'string'}},
                                 'dry_run': {'type': 'boolean'}}, ('schema', 'steps', 'budgets')),
                  'session_id': _SESSION}, ('ir',)), ('Bounded effects on authorized resources.',)),
        (FORM, 'Compile one installed form with source lines, inert callbacks and dependency ASTs. Optionally validate supplied values.',
         _schema({'document_id': {'type': 'string', 'maxLength': 256}, 'expected_sha256': _SHA,
                  'form_id': _ID, 'values': _OBJECT}, ('document_id',)), ()),
        (OBSERVATION, 'Read a cached runtime form observation for a composite SHA-256.',
         _schema({'composite_sha256': _SHA}, ('composite_sha256',)), ()),
        (BLOCK_HEADER, 'Probe the registered public MDL header of a pinned staged model.', _schema(_STAGED, _STAGED), ()),
        (POINT_CLOUD, 'Count pinned LAS points in world XYZ bounds, or inspect LAS/COPC metadata.',
         _schema({**_STAGED, 'metadata_only': {'type': 'boolean'}, 'bounds': {'type': 'array'},
                  'crs': {'type': 'string', 'maxLength': 8192}, 'horizontal_unit': {'type': 'string', 'maxLength': 32},
                  'vertical_unit': {'type': 'string', 'maxLength': 32}}, _STAGED), ()),
        (SNAPSHOT, 'Export an ordered drillhole snapshot from a provisioned read-only source.',
         _schema({'source': _ID, 'template': _selection('collars', 'surveys', 'assays'),
                  'first_hole': {'type': 'string', 'minLength': 1, 'maxLength': 256},
                  'last_hole': {'type': 'string', 'minLength': 1, 'maxLength': 256}}, ('source', 'template')),
         ('Create a new CSV snapshot artifact.',)),
        (POOL, 'Read counters from the configured clean-on-write warm pool.', _schema({}, ()), ()),
    )
    for op_id, description, schema, effects in routes:
        yield OperationSpec(op_id, op_id.split('.')[0], description, schema, effects, (), _PHASE2,
                            EnvelopeLevel.L2_COMPILED_IR, wrapped_params=False)
    for op_id, (fields, output, effect) in mining_ir.OPS.items():
        properties = {key: _OBJECT if kind in mining_ir._SCOPES or kind == 'segment'
                      else {'type': 'string' if kind == 'description' else 'integer'} for key, kind in fields.items()}
        if op_id == mining_ir.BLOCK_SCAN:
            properties.update(bounds={'type': 'array'}, where=_OBJECT)
            ir_desc = (f'Mining IR call (run via {RUN} or surpac_ir_run). '
                       'Step: {"call":"block.filter_scan@1","args":{"target":{"capability":alias},'
                       '"where":{"field":"gold","op":"gt","value":0}},"as":"out"} (where.op: eq|ne|lt|le|gt|ge). '
                       f'Produces {output}.')
        else:
            ir_desc = f'Mining IR call. Produces {output}. Use {RUN} or surpac_ir_run with step {{"call":"{op_id}","args":{{...}},"as":"var"}}.'
        yield OperationSpec(op_id, op_id.split('.')[0], ir_desc,
                            _schema(properties, fields), (effect,), ('Requires a typed IR call and a current capability.',),
                            _PHASE2, EnvelopeLevel.L2_COMPILED_IR, wrapped_params=False)


@dataclass(frozen=True)
class Phase2Configuration:
    forms_dir: Path | None = None
    form_associations: tuple[FormAssociation, ...] | None = None
    sql_sources: dict = field(default_factory=dict, repr=False)
    warm_pool: object | None = None
    mining_backend_factory: object | None = None


class Phase2Tools:
    def __init__(self, agent, configuration):
        self.agent, self.config = agent, configuration or Phase2Configuration()
        self.authority = mining_ir.CapabilityAuthority()
        self.observations = FormObservationCache(agent.root)
        self._sql_sources = dict(self.config.sql_sources)
        self._form_association_lock = Lock()
        self._form_association_cache = None

    def _installed_form_associations(self, share, forms_dir):
        catalogue = share / 'etc/sysdefaults.ssi'
        with self._form_association_lock:
            try:
                stat = catalogue.stat()
                revision = (catalogue, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
                if self._form_association_cache is None or self._form_association_cache[0] != revision:
                    associations = discover_verified_form_associations(share, forms_dir)
                    self._form_association_cache = (revision, associations)
            except (OSError, UnicodeError):
                self._form_association_cache = None
                return ()
            return self._form_association_cache[1]

    def provision_scl(self, recipe, *, ttl_sec=600):
        """Host-only route. The recipe remains service-owned and binds one native step."""
        if (not isinstance(recipe, dict) or not {'session_id', 'sources', 'program'} <= recipe.keys()
                or recipe.keys() - {'session_id', 'sources', 'program', 'expected_targets'}
                or not isinstance(recipe['program'], list) or len(recipe['program']) != 1):
            raise ValueError('Provision exactly one documented native API step')
        self.agent.validate_native_args('surpac_scl_call', {'params': {**recipe, 'command_id': 'ir-validation'}})
        default_firewall().preflight('native.scl_step@1', recipe)
        generation = self.agent.twins.get(recipe['session_id']).generation
        return self.authority.issue(principal='local-surpac-agent', workspace_generation=generation,
                                    scope=mining_ir.SCL_SCOPE, allowed_ops={mining_ir.SCL_STEP},
                                    resource=deepcopy(recipe), ttl_sec=ttl_sec)

    def compile(self, document, *, principal, generation, session_id):
        compiled = mining_ir.compile_ir(document, self.authority, principal=principal, workspace_generation=generation)
        if 'native_scl' in compiled.effects:
            for token in compiled.capabilities.values():
                try:
                    recipe = self.authority.resolve(token, principal=principal, workspace_generation=generation,
                        scope=mining_ir.SCL_SCOPE, op_id=mining_ir.SCL_STEP).resource
                except OperationRejected:
                    continue
                if not isinstance(recipe, dict) or not session_id or session_id != recipe.get('session_id'):
                    raise OperationRejected('SURPAC_E403_MINING_CAPABILITY', 'Select the original session bound to the SCL recipe.')
        return compiled

    @staticmethod
    def handles(spec):
        return spec.tool_name == _PHASE2

    @staticmethod
    def writes_ledger(op_id):
        return op_id == SNAPSHOT

    def _staged(self, args, suffixes):
        root = self.agent.root
        batch_id, role, pin = (args[key] for key in _STAGED)
        rel = f'runs/input-batches/{batch_id}'
        try:
            receipt = geo_icd.project_file(root, f'{rel}/receipt.json')
            if receipt != root / rel / 'receipt.json' or receipt.stat().st_size > 256 * 1024:
                raise ValueError('Redirected or oversized receipt')
            with receipt.open(encoding='utf-8') as stream:
                manifest = json.load(stream)
            if manifest.get('schema') != 'surpac-input-batch/v1' or manifest.get('batch_id') != batch_id:
                raise ValueError('Wrong receipt type')
            matches = [item for item in manifest['files'] if item.get('role') == role]
            if len(matches) != 1 or matches[0]['sha256'] != pin:
                raise ValueError('Artifact SHA pin differs from the stage receipt')
            item = matches[0]
            path = geo_icd.project_file(root, item['path'])
            if path.suffix.casefold() not in suffixes or path != root / rel / (role + path.suffix):
                raise ValueError('Stage path differs from the selected batch, role or format')
            artifact = ImmutableArtifact.pin(path, pin)
            if artifact.identity[2] != item['size_bytes']:
                raise ValueError('Artifact size differs from the stage receipt')
            return artifact
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            raise OperationRejected('SURPAC_E412_PHASE2_ARTIFACT', 'Select the exact batch, role and SHA-256 from a staged artifact.') from None

    def _read(self, op_id, args):
        if op_id == FORM:
            forms_dir = self.config.forms_dir
            associations = self.config.form_associations
            share = None
            if forms_dir is None:
                from surpac_bridge.runtime import surpac_share
                share = surpac_share(self.agent.root)
                forms_dir = share / 'resource/forms'
            if not Path(forms_dir).is_dir():
                raise OperationRejected('SURPAC_E410_FORMS_DIRECTORY', 'Configure the installed Surpac forms directory.')
            if ('values' in args) != ('form_id' in args):
                raise OperationRejected('SURPAC_E422_FORM_ARGUMENTS', 'Supply form_id and values together for validation.')
            if share is not None and associations is None:
                associations = self._installed_form_associations(share, forms_dir)
            form = FormCompiler(forms_dir, associations=associations or ()).compile(
                args['document_id'], expected_sha256=args.get('expected_sha256'))
            if 'values' in args:
                selected = [item for item in form['forms'] if item['form_id'] == args['form_id']]
                if len(selected) != 1:
                    raise OperationRejected('SURPAC_E422_FORM_ARGUMENTS', 'Select one exact compiled form ID.')
                return validate_form(selected[0], args['values'])
            return form
        if op_id == OBSERVATION:
            return dict(observation=self.observations.get(args['composite_sha256']))
        if op_id == BLOCK_HEADER:
            asset = self._staged(args, {'.mdl'})
            return BlockModelReader.open(asset, MDL_PROBE).probe()
        if op_id == POINT_CLOUD:
            from surpac_bridge.sidecar_pointcloud import PointCloudReader
            asset = self._staged(args, {'.las', '.laz'})
            reader = PointCloudReader.open(asset, **{key: args[key] for key in ('crs', 'horizontal_unit', 'vertical_unit') if key in args})
            value = dict(header=asdict(reader.header), sha256=asset.sha256)
            if not args.get('metadata_only'):
                value['selected_points'] = sum(len(batch['x']) for batch in reader.scan(args.get('bounds'), projection=('x',)))
            return value
        if op_id == POOL:
            pool = self.config.warm_pool
            return dict(configured=pool is not None, **(pool.status() if pool else {}))
        raise OperationRejected('SURPAC_E422_MINING_IR_ONLY', 'Run this typed call inside a surpac-mining-ir/v2.1 plan.')

    async def read_or_issue(self, op_id, args, *, generation, principal):
        try:
            if op_id != ISSUE:
                return await asyncio.to_thread(self._read, op_id, args)
            scope = args['scope']
            string_scope = scope == mining_ir.STR_SCOPE
            target = await asyncio.to_thread(self._staged, args, {'.str'} if string_scope else {'.csv', '.mdl'})
            if not string_scope:
                track = MDL_BINARY_V1_V3_V4 if target.path.suffix.casefold() == '.mdl' else NATIVE_CSV
                target = await asyncio.to_thread(BlockModelReader.open, target, track)
            capability = self.authority.issue(principal=principal, workspace_generation=generation, scope=scope,
                                              allowed_ops=args['allowed_ops'], resource=target)
            return dict(capability=capability.token, expires_at=capability.expires_at, scope=capability.scope,
                        workspace_generation=generation, allowed_ops=sorted(capability.allowed_ops))
        except OperationRejected:
            raise
        except (ValueError, OSError) as issue:
            raise OperationRejected('SURPAC_E422_PHASE2_INPUT', 'Phase 2 input failed format or authority validation.') from issue

    async def _scl(self, recipe, operation_id, ordinal, generation):
        from core_mcp_tools import native_payload

        if self.agent.twins.get(recipe['session_id']).generation != generation:
            raise OperationRejected('SURPAC_E412_WORKSPACE_GENERATION', 'The original SCL workspace generation changed.')
        command_id = f'ir-{operation_id}-{ordinal}'
        params = dict(params={**recipe, 'command_id': command_id})
        default_firewall().preflight('native.scl_step@1', recipe)
        reply = await self.agent.native_call('surpac_scl_call', params)
        status_params = dict(params=dict(session_id=recipe['session_id'], command_id=command_id))
        while not reply.isError and native_payload(reply).get('state') in _SCL_PENDING:
            await asyncio.sleep(0.1)
            reply = await self.agent.native_call('surpac_function_get', status_params)
        data = native_payload(reply)
        receipt = data.get('api_result') or {}
        steps = receipt.get('steps', [])
        if (reply.isError or data.get('state') != 'RETURNED_OK'
                or data.get('session_id') != recipe['session_id'] or data.get('command_id') != command_id
                or receipt.get('program_state') != 'SUCCEEDED' or len(steps) != 1
                or steps[0].get('id') != recipe['program'][0]['id']):
            raise OperationRejected('SURPAC_E202_OUTCOME_UNKNOWN', 'Reconcile the original compiled SCL command before retrying.')
        return dict(count=len(steps))

    async def run(self, compiled, operation_id):
        def scl(recipe, identity, ordinal):
            return self._scl(recipe, identity, ordinal, compiled.workspace_generation)

        factory = self.config.mining_backend_factory or mining_ir.LocalMiningBackend
        backend = factory(self.agent.root, operation_id, scl_runner=scl)
        try:
            value = await mining_ir.execute_ir(compiled, self.authority, backend)
        except mining_ir.IRExecutionError as issue:
            return DispatchResult(OUTCOME_UNKNOWN if issue.uncertain else NOT_SUBMITTED, {},
                                  code=issue.code, cause=issue.cause)
        return DispatchResult(COMMITTED, value)

    def export_snapshot(self, args, operation_id):
        snapshot = self._sql_sources.get(args['source'])
        if snapshot is None:
            return DispatchResult(NOT_SUBMITTED, {}, code='SURPAC_E404_SQL_SOURCE',
                                  cause='Select a host-provisioned read-only database source alias.')
        relative = f'runs/mining-snapshots/{operation_id}.csv'
        try:
            path = geo_icd.project_file(self.agent.root, relative)
            if path != self.agent.root / relative or path.exists():
                return unknown_outcome()
            path.parent.mkdir(parents=True, exist_ok=True)
            value = snapshot.export_csv(path, args['template'], first_hole=args.get('first_hole'), last_hole=args.get('last_hole'))
            value['artifacts'] = [geo_icd.artifact_fingerprint(self.agent.root, relative)]
        except (OSError, ValueError):
            if 'path' in locals() and path.exists():
                return unknown_outcome()
            return DispatchResult(NOT_SUBMITTED, {}, code='SURPAC_E422_SQL_SNAPSHOT',
                                  cause='The selected read-only snapshot could not be completed.')
        return DispatchResult(COMMITTED, value, relative)


def read_reply(value):
    return dict(make_diagnostic('SURPAC_OK', 'Completed.', ok=True,
                                envelope_level=EnvelopeLevel.L2_COMPILED_IR, effect_state='COMMITTED'), result=value)
