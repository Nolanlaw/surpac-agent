"""Phase 2 contract, adversarial boundaries and local scale checks."""

from __future__ import annotations

import asyncio
from collections import Counter
import csv
import hashlib
import json
from pathlib import Path
import sqlite3
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'tools')]

from agent_mcp import AgentMCP
from phase2_mcp import Phase2Configuration
from surpac_bridge.diagnostics import OperationRejected
from surpac_bridge.form_compiler import (FormAssociation, FormCompiler, FormObservationCache, FormTier,
                                         evaluate_dependency, parse_dependency, validate_form)
from surpac_bridge.mining_ir import (BLOCK_SCAN, BLOCK_SCOPE, MIDPOINT, QUERY, SCHEMA, SCL_SCOPE, SCL_STEP, SET_DESC,
                                     STR_SCOPE, CapabilityAuthority, IRExecutionError, LocalMiningBackend,
                                     compile_ir, execute_ir)
from surpac_bridge.session_commands import read_native_string
from surpac_bridge.sidecar_blockmodel import (INTERNAL_HEADER_SIZE, INTERNAL_LAYOUT, MDL_PROBE, NATIVE_CSV,
                                             UNREGISTERED, BlockModelReader, CsvColumn, CsvLayout, GridTransform,
                                             ImmutableArtifact, mdl_binary_probe, parse_blockmodel_data_header)
from surpac_bridge.sidecar_pointcloud import PointCloudReader, cms_signed_deviation
from surpac_bridge.sidecar_sql_snapshot import DrillholeSnapshot, PostgreSQLSnapshot, SnapshotError, SQLiteSnapshot
from surpac_bridge.vendor_errata import VendorErrataFirewall
from surpac_bridge.warm_pool import WarmPoolError, WarmPoolSupervisor


PRINCIPAL = 'local-surpac-agent'
INSTALLED_FORMS = Path(r'E:\Surpac\share\resource\forms')
SYNTHETIC_MDL = ROOT / 'examples/stope_optimizer/sso_synthetic.mdl'


def packed(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(',', ':')).encode('utf-8')


def staged_str(path, count):
    with path.open('w', encoding='gb18030', newline='') as stream:
        writer = csv.writer(stream, lineterminator='\n')
        writer.writerow(['Original label', '', 'Measured vertices'])
        writer.writerow([0, 12, 34, 56, 78, 90, 12])
        for sid in range(count, 0, -1):
            writer.writerow([sid, sid + 0.25, sid + 0.5, sid + 0.75, f'{sid}-a', 'A', *([''] * 97), 'D100'])
            writer.writerow([sid, sid + 0.25, sid + 2.5, sid + 2.75, f'{sid}-b', 'B'])
        writer.writerow([0, 0, 0, 0, 'END'])


def call(op, name, **args):
    return {'call': op, 'args': args, 'as': name}


def plan(steps, tokens=None, *, calls=3000, dry_run=False, wall=20, timeout=8, return_bytes=4096):
    return dict(schema=SCHEMA, capabilities=tokens or {}, dry_run=dry_run, steps=steps,
                budgets=dict(max_native_calls=calls, max_return_bytes=return_bytes,
                             per_call_timeout_sec=timeout, max_wall_sec=wall))


def query(alias='target'):
    return call(QUERY, 'segments', target={'capability': alias})


def loop(steps, maximum=1000):
    return dict(for_each='segments', order_by=['string_id', 'segment_index'], max_items=maximum, steps=steps, **{'as': 's'})


def aggregate(name, kind, value=True):
    return dict(aggregate=name, reducer=kind, value=value)


class WorkspaceTest:
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / 'tests', prefix='phase2-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)


class MiningIRTests(WorkspaceTest, unittest.IsolatedAsyncioTestCase):
    async def test_one_thousand_strings_through_core_dry_run_commit_and_readback(self):
        source = self.root / 'selection.str'
        staged_str(source, 1000)
        pin = hashlib.sha256(source.read_bytes()).hexdigest()
        agent = AgentMCP(self.root, profile='core')
        staged = await agent.call_tool('surpac_stage_artifacts', dict(batch_id='geometry', files={'lines': str(source)}))
        self.assertFalse(staged.isError, staged.structuredContent)
        grant = await agent.call_tool('surpac_operation_run', dict(op_id='mining.capability.issue@1', idempotency_key='grant',
            arguments=dict(batch_id='geometry', role='lines', expected_sha256=pin, scope=STR_SCOPE,
                           allowed_ops=[QUERY, SET_DESC, MIDPOINT])))
        self.assertFalse(grant.isError, grant.structuredContent)
        token = grant.structuredContent['result']['capability']
        segment = {'ref': 's'}
        use = {'ref': 's.string_id'}
        edits = [call(SET_DESC, 'updated', segment=segment, field=2, value='reviewed'),
                 call(MIDPOINT, 'inserted', segment=segment, edge_index=0),
                 {'emit_metric': 'edited_segments', 'object': {'ref': 'inserted'}}]
        reports = [aggregate(reducer, reducer, use) for reducer in ('count', 'min', 'max', 'sum', 'mean', 'distinct_count')]
        body = [dict(when={'ge': [{'ref': 's.point_count'}, 2]}, on_unknown='abort', then=edits),
                dict(when='UNKNOWN', on_unknown='skip', then=edits),
                dict(when='FALSE', on_unknown='abort', then=[aggregate('unexpected', 'count')], **{'else': reports})]
        document = plan([query(), loop(body)], {'target': token}, calls=4001, dry_run=True)
        first = await agent.call_tool('surpac_ir_run', {'ir': document})
        second = await agent.call_tool('surpac_ir_run', {'ir': document})
        self.assertFalse(first.isError, first.structuredContent)
        self.assertEqual(first.structuredContent, second.structuredContent)
        self.assertEqual(first.structuredContent['result']['max_native_calls'], 4001)
        self.assertFalse((self.root / 'runs/operations').exists())
        self.assertFalse((self.root / 'runs/mining-ir').exists())
        document['dry_run'] = False
        arguments = dict(ir=document, idempotency_key='edit-one-batch')
        start = time.perf_counter()
        reply = await agent.call_tool('surpac_ir_run', arguments)
        elapsed = time.perf_counter() - start
        self.assertFalse(reply.isError, reply.structuredContent)
        self.assertEqual(reply.structuredContent['state'], 'COMMITTED')
        result = reply.structuredContent['result']
        self.assertEqual(result['native_calls'], 2001)
        self.assertEqual(result['metrics']['edited_segments'],
                         dict(count=1000, last_object=dict(string_id=1000, segment_index=0, point_count=3)))
        self.assertEqual(result['aggregates'], dict(count=1000, min=1, max=1000, sum=500500,
                                                    mean=500.5, distinct_count=1000))
        self.assertLess(len(packed(result)), 1024)
        artifact, = result['artifacts']
        output = self.root / artifact['path']
        self.assertEqual(hashlib.sha256(output.read_bytes()).hexdigest(), artifact['sha256'])
        actual = read_native_string(output)
        self.assertEqual(len(actual), 3000)
        for sid, (first_row, midpoint, last_row) in zip(range(1000, 0, -1), zip(actual[::3], actual[1::3], actual[2::3])):
            self.assertEqual([row['string_id'] for row in (first_row, midpoint, last_row)], [sid] * 3)
            self.assertEqual([row['point_index'] for row in (first_row, midpoint, last_row)], [0, 1, 2])
            self.assertEqual((first_row['d1'], first_row['d2'], first_row['d100']), (f'{sid}-a', 'reviewed', 'D100'))
            self.assertEqual((last_row['d1'], last_row['d2']), (f'{sid}-b', 'reviewed'))
            self.assertEqual((midpoint['x'], midpoint['y'], midpoint['z'], midpoint['d1'].strip()),
                             (sid + 1.5, sid + 0.25, sid + 1.75, ''))
        self.assertEqual(output.read_bytes().splitlines()[:2], source.read_bytes().splitlines()[:2])
        self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), pin)
        repeat = await agent.call_tool('surpac_ir_run', arguments)
        self.assertTrue(repeat.structuredContent['reused'])
        self.assertEqual(repeat.structuredContent['operation_id'], reply.structuredContent['operation_id'])
        record = agent.ledger.get(reply.structuredContent['operation_id'])
        self.assertEqual(set(record['args']), {'plan_sha256', 'session_id'})
        print(f'PHASE2_METRIC ir_strings=1000 calls=2001 seconds={elapsed:.3f} summary_bytes={len(packed(result))}', flush=True)

    def grant(self, authority=None, *, allowed=None, ttl_sec=60):
        source = self.root / 'input.str'
        staged_str(source, 2)
        authority = authority or CapabilityAuthority()
        issued = authority.issue(principal=PRINCIPAL, workspace_generation=2, scope=STR_SCOPE,
            allowed_ops=allowed or {QUERY, SET_DESC, MIDPOINT}, resource=ImmutableArtifact.pin(source), ttl_sec=ttl_sec)
        return authority, issued

    async def test_forbidden_flow_and_control_injection_are_rejected_before_execution(self):
        authority, capability = self.grant()
        tokens = {'target': capability.token}
        edit = call(MIDPOINT, 'edit', segment={'ref': 's'}, edge_index=0)
        valid = [query(), loop([edit], maximum=2)]
        bad_nodes = [
            [dict(while_=True, steps=[])],
            [dict(recurse='main')],
            [call({'ref': 'external_command'}, 'invalid', target={'capability': 'target'})],
            [call(QUERY, 'segments', target='C:/raw.str')],
            [call(QUERY, 'segments', target={'capability': '../../raw.str'})],
            [call(MIDPOINT, 'result', segment={'string_id': 1}, edge_index=0)],
            [query(), {**valid[1], 'order_by': ['string_id']}],
            [query(), {**valid[1], 'max_items': 10001}],
            [query(), {**valid[1], 'steps': []}],
            [query(), loop([edit, {'emit_metric': 'bad', 'object': {'ref': 'edit'}}], maximum=2)],
            [query(), loop([dict(when='TRUE', on_unknown='skip', then=[{'emit_metric': 'bad', 'object': {'ref': 's'}}])])],
            [dict(when='TRUE', then=[])],
        ]
        for node in bad_nodes:
            with self.subTest(node=node), self.assertRaises(OperationRejected):
                compile_ir(plan(node, tokens), authority, principal=PRINCIPAL, workspace_generation=2)
        for document in (plan(valid, tokens, calls=2), plan(valid, tokens, return_bytes=10)):
            with self.assertRaisesRegex(OperationRejected, 'SURPAC_E422_MINING_BUDGET'):
                compile_ir(document, authority, principal=PRINCIPAL, workspace_generation=2)
        valid_plan = compile_ir(plan(valid, tokens), authority, principal=PRINCIPAL, workspace_generation=2)
        self.assertEqual(valid_plan.calls, 3)
        with self.assertRaises(TypeError):
            valid_plan.steps[1]['steps'][0]['call'] = QUERY
        with self.assertRaisesRegex(OperationRejected, 'static effect plan exceeds'):
            compile_ir(plan([], dry_run=True, return_bytes=160), authority, principal=PRINCIPAL, workspace_generation=2)

    async def test_capability_binds_principal_generation_scope_allowed_actions_and_expiry(self):
        now = [100.0]
        authority, capability = self.grant(CapabilityAuthority(clock=lambda: now[0]), allowed={QUERY}, ttl_sec=1)
        document = plan([query()], {'target': capability.token})
        for principal, generation in [('another-principal', 2), (PRINCIPAL, 3)]:
            with self.assertRaisesRegex(OperationRejected, 'SURPAC_E403_MINING_CAPABILITY'):
                compile_ir(document, authority, principal=principal, workspace_generation=generation)
        for steps in ([call(BLOCK_SCAN, 'blocks', target={'capability': 'target'})],
                      [query(), loop([call(MIDPOINT, 'edit', segment={'ref': 's'}, edge_index=0)], maximum=2)]):
            with self.assertRaisesRegex(OperationRejected, 'SURPAC_E403_MINING_CAPABILITY'):
                compile_ir(plan(steps, document['capabilities']), authority, principal=PRINCIPAL, workspace_generation=2)
        forged = {**document, 'capabilities': {'target': 'F' * 43}}
        with self.assertRaisesRegex(OperationRejected, 'SURPAC_E403_MINING_CAPABILITY'):
            compile_ir(forged, authority, principal=PRINCIPAL, workspace_generation=2)
        compiled = compile_ir(document, authority, principal=PRINCIPAL, workspace_generation=2)
        now[0] = 101.0
        with self.assertRaisesRegex(IRExecutionError, 'SURPAC_E403_MINING_CAPABILITY'):
            await execute_ir(compiled, authority, LocalMiningBackend(self.root, '9' * 32))
        self.assertFalse((self.root / 'runs').exists())

    async def test_kleene_conditions_cardinality_and_unknown_abort_leave_no_output(self):
        authority, issued = self.grant()
        tokens = {'target': issued.token}
        test = {'all': ['UNKNOWN', {'lt': [{'ref': 's.point_count'}, 0]}]}
        body = [dict(when=test, on_unknown='abort', then=[aggregate('wrong', 'count')], **{'else': [aggregate('seen', 'count')]}),
                call(MIDPOINT, 'inserted', segment={'ref': 's'}, edge_index=0),
                dict(when='UNKNOWN', on_unknown='abort', then=[])]
        for maximum, error in ((1, 'SURPAC_E422_MINING_CARDINALITY'), (2, 'SURPAC_E412_MINING_UNKNOWN')):
            program = compile_ir(plan([query(), loop(body, maximum)], tokens), authority,
                                 principal=PRINCIPAL, workspace_generation=2)
            with self.assertRaisesRegex(IRExecutionError, error) as caught:
                await execute_ir(program, authority, LocalMiningBackend(self.root, '3' * 32))
            self.assertFalse(caught.exception.uncertain)
        self.assertFalse((self.root / 'runs').exists())

    async def test_per_call_and_wall_watchdogs_mark_dispatched_effect_uncertain(self):
        authority = CapabilityAuthority()
        recipe = authority.issue(principal=PRINCIPAL, workspace_generation=2, scope=SCL_SCOPE, allowed_ops={SCL_STEP}, resource={})
        for wall, timeout in ((1, .04), (.04, 1)):
            started, cancelled = asyncio.Event(), asyncio.Event()

            async def stalled(*args):
                started.set()
                try:
                    await asyncio.sleep(5)
                finally:
                    cancelled.set()

            compiled = compile_ir(plan([call(SCL_STEP, 'native', target={'capability': 'scl'})],
                {'scl': recipe.token}, wall=wall, timeout=timeout), authority,
                principal=PRINCIPAL, workspace_generation=2)
            begin = time.perf_counter()
            with self.assertRaisesRegex(IRExecutionError, 'SURPAC_E408_MINING_TIMEOUT') as caught:
                await execute_ir(compiled, authority, LocalMiningBackend(self.root, 'a' * 32, scl_runner=stalled))
            self.assertTrue(started.is_set())
            self.assertTrue(caught.exception.uncertain)
            self.assertLess(time.perf_counter() - begin, 0.8)
            await asyncio.wait_for(cancelled.wait(), 0.3)

    async def test_ir_block_selection_and_single_receipted_scl_recipe(self):
        block_file = self.root / 'blocks.csv'
        block_file.write_text('x,y,z,rock\n0,0,0,ore\n1,0,0,waste\n2,0,0,ore\n', encoding='utf-8')
        scl_step = dict(id='count', receiver='sclDatabases', method='SclCountItems', args=[])
        native = AsyncMock(return_value=dict(state='SUBMITTED'))

        async def status(args):
            return dict(state='RETURNED_OK', **args['params'], api_result=dict(program_state='SUCCEEDED', steps=[dict(id='count')]))

        agent = AgentMCP(self.root, profile='core', backend={'surpac_scl_call': native, 'surpac_function_get': status})
        block = agent.phase2.authority.issue(principal=PRINCIPAL, workspace_generation=0, scope=BLOCK_SCOPE,
            allowed_ops={BLOCK_SCAN}, resource=BlockModelReader.open(block_file, NATIVE_CSV))
        recipe = agent.phase2.provision_scl(dict(session_id='owned', program=[scl_step],
            sources=[dict(document_id='installed-scl-reference', source_sha256='1' * 64)]))
        document = plan([call(BLOCK_SCAN, 'blocks', target={'capability': 'block'}, bounds=[[0, 0, 0], [1, 0, 0]],
                              where=dict(field='rock', op='eq', value='ore')),
                         aggregate('blocks', 'sum', {'ref': 'blocks.count'}),
                         call(SCL_STEP, 'scl', target={'capability': 'scl'}), aggregate('steps', 'sum', {'ref': 'scl.count'})],
                        dict(block=block.token, scl=recipe.token), calls=2)
        rejected = await agent.call_tool('surpac_ir_run', dict(idempotency_key='wrong', session_id='other', ir=document))
        self.assertEqual(rejected.structuredContent['diagnostic']['code'], 'SURPAC_E403_MINING_CAPABILITY')
        reply = await agent.call_tool('surpac_operation_run', dict(op_id='mining.ir.run@2', idempotency_key='scoped-native',
                                                                arguments=dict(session_id='owned', ir=document)))
        self.assertFalse(reply.isError, reply.structuredContent)
        self.assertEqual(reply.structuredContent['result']['aggregates'], dict(blocks=1, steps=1))
        native.assert_awaited_once()


class FormTests(WorkspaceTest, unittest.TestCase):
    def test_composite_lines_dependency_validation_inert_callbacks_and_proof_pin(self):
        panel = self.root / 'panel.tcl'
        panel.write_text('''GuidoField grade {
-format double
-low_bound 0
-dependency {"[$mode getCurrentValue]" in {mine stock} && !($stage < 2 || $stage > 5)}
}
''', encoding='utf-8')
        page = self.root / 'Modern.tcl'
        page.write_text('''GuidoForm ModernPanel {
GuidoField mode {
-default mine
}
GuidoField stage {
-format integer
-default 2
}
GuidoScript forms/panel.tcl
}
''', encoding='utf-8')
        compiler = FormCompiler(self.root)
        base = compiler.compile('Forms/Modern.tcl')
        self.assertEqual(base['tier'], FormTier.VALIDATABLE)
        description, = base['forms']
        grade = description['fields']['grade']
        self.assertEqual((grade['source_file'], grade['line']), ('Forms/panel.tcl', 1))
        self.assertEqual({item['source_file'] for item in base['dependencies']}, {'Forms/Modern.tcl', 'Forms/panel.tcl'})
        self.assertTrue(description['dependencies_resolvable'])
        self.assertTrue(validate_form(description, dict(grade=2.5))['valid'])
        self.assertEqual(validate_form(description, dict(stage=7, grade=2.5))['issues'], [dict(field='grade', code='INACTIVE_FIELD')])
        self.assertEqual(validate_form(description, dict(grade=-1))['issues'], [dict(field='grade', code='INVALID_VALUE')])
        self.assertEqual(evaluate_dependency(grade['active_when'][0], dict(stage=2)), None)
        self.assertFalse(evaluate_dependency(parse_dependency('{$unknown && false}'), {}))
        self.assertTrue(evaluate_dependency(parse_dependency('{$unknown || true}'), {}))
        self.assertFalse(evaluate_dependency(parse_dependency('{$stage != 2}'), dict(stage='2')))
        for opaque in ('{[exec calc] == 0}', '{$a; exec calc}', '{"also[$name doSomething]" eq x}'):
            with self.assertRaises(ValueError):
                parse_dependency(opaque)
        proof = FormAssociation('Forms/Modern.tcl', 'ModernPanel', 'KNOWN EXPLICIT COMMAND', base['composite_sha256'], 'catalog-proof:1')
        trusted = FormCompiler(self.root, associations=[proof])
        self.assertEqual(trusted.compile('Forms/Modern.tcl')['tier'], FormTier.UNATTENDED_SUBMITTABLE)
        cache = FormObservationCache(self.root, max_entries=1)
        key = base['composite_sha256']
        record = dict(composite_sha256=key, fields=[dict(name='grade', observed=True)])
        cache.remember(key, record)
        record['fields'].clear()
        self.assertEqual(len(cache.get(key)['fields']), 1)
        with self.assertRaises(ValueError):
            cache.remember('1' * 64, record)
        panel.write_text(panel.read_text().replace('-format double', '-action initial {open never-created w}\n-validation {return 1}\n-format double'),
                         encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'SHA-256'):
            trusted.compile('Forms/Modern.tcl', expected_sha256=key)
        changed = trusted.compile('Forms/Modern.tcl')
        fresh = FormAssociation('Forms/Modern.tcl', 'ModernPanel', 'KNOWN EXPLICIT COMMAND', changed['composite_sha256'], 'catalog-proof:2')
        self.assertEqual(FormCompiler(self.root, associations=[fresh]).compile('Forms/Modern.tcl')['tier'], FormTier.VALIDATABLE)
        description, = changed['forms']
        self.assertTrue(description['inert_callback_present'])
        self.assertEqual([(item['kind'], item['line'], item['file_effect']) for item in description['callback_summaries']],
                         [('action', 2, 'POSSIBLE'), ('validation', 3, 'NONE')])
        self.assertNotIn('never-created', json.dumps(description['callback_summaries']))
        self.assertFalse((self.root / 'never-created').exists())
        self.assertIsNone(cache.get(changed['composite_sha256']))

    def test_cycles_redirected_references_and_dynamic_forms_are_inert(self):
        (self.root / 'One.tcl').write_text('''if {$select} {
GuidoForm Inside {
GuidoField item {
-dependency {[$other getItemAt 0] eq "X"}
}
GuidoScript forms/Two.tcl
include ../outside.tcl
}
}
''', encoding='utf-8')
        (self.root / 'Two.tcl').write_text('include One.tcl\n', encoding='utf-8')
        result = FormCompiler(self.root).compile('Forms/One.tcl')
        instance, = result['forms']
        self.assertTrue(instance['runtime_declaration'])
        self.assertFalse(instance['dependencies_resolvable'])
        self.assertEqual(instance['tier'], FormTier.VALIDATABLE)
        self.assertEqual({item['reason'] for item in result['issues']},
                         {'INCLUDE_CYCLE_OR_LIMIT', 'OPAQUE_OR_REDIRECTED_INCLUDE', 'OPAQUE_DEPENDENCY'})
        self.assertEqual(instance['line'], 2)
        with self.assertRaises(ValueError):
            FormCompiler(self.root).compile('Forms/../outside.tcl')

    @unittest.skipUnless(INSTALLED_FORMS.is_dir(), 'Installed Surpac forms directory is absent')
    def test_real_installation_scans_840_tcl_files_including_named_forms(self):
        start = time.perf_counter()
        forms = FormCompiler(INSTALLED_FORMS).scan()
        elapsed = time.perf_counter() - start
        self.assertEqual(len(forms), 840)
        results = {form['document_id']: form for form in forms}
        for name in ('IK3D', 'COKB3D', 'AuditTrail', 'DiagonalFiringSequence', 'CloudLexicographicMeshing'):
            result = results[f'Forms/{name}.tcl']
            self.assertTrue(any(item['fields'] or item['tables'] for item in result['forms']))
            self.assertTrue(all(item['line'] > 0 for item in result['forms']))
        counts = Counter(item['tier'] for item in forms)
        self.assertEqual(sum(counts.values()), 840)
        self.assertGreater(counts[FormTier.VALIDATABLE], 0)
        print(f'PHASE2_METRIC forms=840 seconds={elapsed:.3f} ' + ' '.join(f'{tier}={counts[tier]}' for tier in FormTier), flush=True)


class VendorAndCoreTests(WorkspaceTest, unittest.IsolatedAsyncioTestCase):
    async def test_all_ten_errata_entries_and_native_pre_dispatch_blocks(self):
        firewall = VendorErrataFirewall()
        functions = ['SMOOTH STRINGS', 'CONTOUR SMOOTH', 'DTM MATHS', 'BM SAVE MODEL', 'W33', 'SURVEY NETWORK ADJUSTMENT',
                     'DIGITISER', 'BM EXPORT WHITTLE', 'FILE SAVE']
        matched = [item for name in functions for item in firewall.match('native.function_open@1', {'function_name': name})]
        matched.extend(firewall.match('native.scl@1', {'program': [{'method': 'SclUpdateRow'}, {'command': 'SclOpenDatabase'}]}))
        self.assertEqual(len({rule['id'] for rule in matched}), 10)
        self.assertEqual(len(matched), 11)
        self.assertEqual({rule['id'] for rule in firewall.describe('native.scl@1')}, {rule['id'] for rule in matched})
        self.assertTrue(all(rule['alternative'] and rule['evidence'] for rule in matched))
        self.assertFalse(VendorErrataFirewall(release='another-release').describe('native.scl@1'))
        with self.assertRaises(OperationRejected):
            firewall.preflight('native.scl@1', {'program': [{'method': 'SclUpdateRow', 'expect': 1}]})
        with self.assertRaises(OperationRejected):
            firewall.preflight('native.scl@1', {'program': [{'method': 'SclFunction', 'args': [{'var': 'function'}]}]})
        open_form, app, scl = AsyncMock(), AsyncMock(), AsyncMock()
        agent = AgentMCP(self.root, profile='core', backend={'surpac_function_open': open_form,
            'surpac_app_call': app, 'surpac_scl_call': scl})
        desc = await agent.call_tool('surpac_describe_operation', {'op_id': 'native.function_open@1'})
        self.assertFalse(desc.isError)
        self.assertIn('BM SAVE MODEL', {name for entry in desc.structuredContent['operation']['vendor_errata'] for name in entry['names']})
        legacy_fields = dict(session_id='owned', command_id='errata', catalog_sha256='1' * 64)
        for i, name in enumerate(functions[:6]):
            rejected = await agent.call_tool('surpac_operation_run', dict(op_id='native.function_open@1', idempotency_key=f'block-{i}',
                arguments=dict(legacy_fields, function_name=name)))
            self.assertTrue(rejected.isError, rejected.structuredContent)
            self.assertEqual(rejected.structuredContent['diagnostic']['code'], 'SURPAC_E422_VENDOR_ERRATA_BLOCK')
            self.assertTrue(rejected.structuredContent['diagnostic']['remediation_steps'])
        rejected = await agent.call_tool('surpac_operation_run', dict(op_id='native.app_call@1', idempotency_key='block-app',
            arguments=dict(session_id='owned', command_id='app', function_name='SURVEY NETWORK ADJUSTMENT',
                           script='test.tcl', source_sha256='1'*64, parameters={})))
        self.assertEqual(rejected.structuredContent['diagnostic']['code'], 'SURPAC_E422_VENDOR_ERRATA_BLOCK')
        rejected = await agent.call_tool('surpac_ir_run', dict(session_id='owned', command_id='block-scl', idempotency_key='block-scl',
            sources=[dict(document_id='test', source_sha256='1' * 64)],
            program=[dict(id='step', command='SclFunction', args=[{'literal': ' bm  save model '}, ''])]))
        self.assertEqual(rejected.structuredContent['diagnostic']['code'], 'SURPAC_E422_VENDOR_ERRATA_BLOCK')
        for backend in (open_form, app, scl):
            backend.assert_not_awaited()
        self.assertFalse((self.root / 'runs/operations').exists())
        open_form.return_value = dict(state='RETURNED_OK')
        warned = await agent.call_tool('surpac_operation_run', dict(op_id='native.function_open@1', idempotency_key='warn',
            arguments=dict(legacy_fields, function_name='DIGITISER')))
        self.assertFalse(warned.isError, warned.structuredContent)
        self.assertEqual(warned.structuredContent['result']['vendor_errata'][0]['severity'], 'WARN')

    async def test_core_twenty_schema_document_and_legacy_hashes(self):
        agent = AgentMCP(self.root, profile='core')
        listed = await agent.list_tools()
        size = len(packed([tool.model_dump(mode='json', exclude_none=True) for tool in listed]))
        self.assertEqual(len(listed), len({item.name for item in listed}))
        self.assertEqual(len(listed), 20)
        self.assertEqual(sum(item.outputSchema is not None for item in listed), 20)
        self.assertLessEqual(size, 22_000)
        for name in ('mining.ir.run@2', QUERY, SET_DESC, MIDPOINT, BLOCK_SCAN, SCL_STEP, 'forms.compile@1',
                     'forms.observation@1', 'block.probe@1', 'pointcloud.scan@1', 'sql.snapshot@1', 'pool.status@1'):
            result = await agent.call_tool('surpac_describe_operation', {'op_id': name})
            self.assertFalse(result.isError, name)
        old = sorted(await AgentMCP(self.root, profile='legacy').list_tools(), key=lambda item: item.name)
        self.assertEqual(len(old), 110)
        names = hashlib.sha256(packed([item.name for item in old])).hexdigest()
        schemas = hashlib.sha256(packed([[item.name, item.inputSchema] for item in old])).hexdigest()
        self.assertEqual(names, 'dda1387fcf8c0688608cb613f0b161c000b3984085042a64faad3c61e40c8f92')
        self.assertEqual(schemas, '410b1b2e574f0d7b1c9b08382e972d20b51b2f02fb03b1243943b9fa894ff0bc')
        print(f'PHASE2_METRIC core_tools=20 core_bytes={size} core_output_schema=20 legacy_tools=110 names_sha={names} schemas_sha={schemas}', flush=True)

    async def test_read_sidecar_routes_and_snapshot_artifact_through_core(self):
        (self.root / 'Known.tcl').write_text('GuidoForm Named {\n GuidoField amount {\n-format integer\n}\n}\n', encoding='utf-8')
        database, expected_rows = collar_database(self.root)
        config = Phase2Configuration(forms_dir=self.root, sql_sources={'site': DrillholeSnapshot.open_sqlite(database)})
        agent = AgentMCP(self.root, profile='core', phase2=config)

        async def operation(op_id, **args):
            reply = await agent.call_tool('surpac_operation_run', dict(op_id=op_id, idempotency_key='roundtrip-' + op_id, arguments=args))
            self.assertFalse(reply.isError, reply.structuredContent)
            return reply.structuredContent['result']

        form = await operation('forms.compile@1', document_id='Forms/Known.tcl')
        self.assertEqual(form['tier'], 'VALIDATABLE')
        valid = await operation('forms.compile@1', document_id='Forms/Known.tcl', form_id='Named', values=dict(amount=1))
        self.assertTrue(valid['valid'])
        key = form['composite_sha256']
        agent.phase2.observations.remember(key, dict(composite_sha256=key, observed=True))
        self.assertTrue((await operation('forms.observation@1', composite_sha256=key))['observation']['observed'])
        self.assertFalse((await operation('pool.status@1'))['configured'])
        cloud = self.root / 'sample.las'
        cloud.write_bytes(las_payload(2, 0))
        staged = await agent.call_tool('surpac_stage_artifacts', dict(batch_id='sidecars', files={'cloud': str(cloud), 'model': str(SYNTHETIC_MDL)}))
        self.assertFalse(staged.isError, staged.structuredContent)
        pins = {row['role']: row['sha256'] for row in staged.structuredContent['result']['files']}
        mdl = await operation('block.probe@1', batch_id='sidecars', role='model', expected_sha256=pins['model'])
        self.assertEqual(mdl['model_name'], SYNTHETIC_MDL.name)
        result = await operation('pointcloud.scan@1', batch_id='sidecars', role='cloud', expected_sha256=pins['cloud'],
                                 bounds=[[11, 22, 33], [11, 22, 33]])
        self.assertEqual(result['selected_points'], 1)
        snap = await operation('sql.snapshot@1', source='site', template='collars', first_hole='DH0009', last_hole='DH0011')
        self.assertEqual(snap['rows'], 3)
        with (self.root / snap['artifacts'][0]['path']).open(encoding='utf-8', newline='') as stream:
            self.assertEqual(list(csv.reader(stream))[1:], [[str(value) for value in row] for row in expected_rows[9:12]])


class BlockModelTests(WorkspaceTest, unittest.TestCase):
    def test_seven_dimension_native_csv_semantics_and_corruption(self):
        path = self.root / 'blocks.csv'
        header = '_xcen,_ycen,_zcen,_xext,_yext,_zext,grad,rock,code,ore_fraction\n'
        path.write_text(header + '1,2,3,0.125,0.75,2.5,-99,"ore, mixed",007,0.375\n2,3,4,1,2,3,3.5,waste,,1\n', encoding='utf-8')
        layout = CsvLayout(columns=dict(grade=CsvColumn('float', ('', '-99')), code=CsvColumn('int', default='42')),
            attribute_aliases={'grad': 'grade'}, grid_to_world=GridTransform(((0, -1, 0), (1, 0, 0), (0, 0, 1)), (10, 20, 30)))
        reader = BlockModelReader.open(path, NATIVE_CSV, layout=layout)
        first, second = [row for batch in reader.scan(batch_rows=1) for row in batch]
        self.assertEqual(tuple(first[key] for key in 'xyz'), (8, 21, 33))
        self.assertEqual(tuple(first[key] for key in ('dx', 'dy', 'dz')), (.125, .75, 2.5))
        self.assertEqual((first['grade'], second['grade'], first['code'], second['code']), (None, 3.5, 7, 42))
        self.assertEqual((first['rock'], first['ore_fraction']), ('ore, mixed', .375))
        self.assertEqual(list(reader.scan(projection=['x', 'grade'], bounds=((8, 21, 33), (8, 21, 33)),
                                          filter_fn=lambda row: row['ore_fraction'] < 1)), [[{'x': 8.0, 'grade': None}]])
        with self.assertRaises(ValueError):
            list(reader.scan(projection=['absent']))
        with self.assertRaises(ValueError):
            CsvLayout(attribute_aliases={'grad': 'grade', 'GRAD': 'grade2'})
        with self.assertRaises(ValueError):
            GridTransform(((0, 0, 0), (0, 1, 0), (0, 0, 1)), (0, 0, 0))
        for row in ['1,2,3,0,1,2,0,ore,0,1', '1,2,3,1,1,1,nan,ore,0,1', '1,2,3,1,1,1,0,ore,0,1.01',
                    '1,2,3,1,1,1,0,ore,0', '1,2,3,1,1,1,0,"unclosed,0,1']:
            path.write_text(header + row + '\n', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'Invalid native block CSV'):
                list(BlockModelReader.open(path, NATIVE_CSV, layout=layout).scan())
        with self.assertRaisesRegex(ValueError, 'Immutable artifact changed'):
            list(reader.scan())
        path.write_text('x,y,z,rock\n1,2,3,矿石\n', encoding='gb18030')
        encoded = BlockModelReader.open(path, NATIVE_CSV, layout=CsvLayout(encoding='gb18030'))
        self.assertEqual(next(encoded.scan())[0]['rock'], '矿石')

    def test_million_blocks_are_verified_in_order_from_bounded_batches(self):
        path = self.root / 'million.csv'
        total = 1_000_000
        with path.open('w', encoding='utf-8', newline='') as stream:
            stream.write('_xcen,_ycen,_zcen,_xext,_yext,_zext,ore_fraction\n')
            for i in range(total):
                stream.write(f'{i},-2,3,0.125,0.5,1.25,0.25\n')
        start = time.perf_counter()
        reader = BlockModelReader.open(path, NATIVE_CSV)
        count, batches, max_batch, observed_sum = 0, 0, 0, 0
        for batch in reader.scan(projection=['x', 'ore_fraction']):
            self.assertEqual((batch[0]['x'], batch[-1]['x']), (count, count + len(batch) - 1))
            self.assertTrue(all(row['x'] == index and row['ore_fraction'] == .25 for index, row in enumerate(batch, count)))
            count += len(batch)
            max_batch = max(max_batch, len(batch))
            batches += 1
            observed_sum += sum(row['x'] for row in batch)
        elapsed = time.perf_counter() - start
        self.assertEqual((count, batches, max_batch, observed_sum), (total, 20, 50_000, total * (total - 1) / 2))
        print(f'PHASE2_METRIC block_rows={count} batches={batches} max_batch={max_batch} seconds={elapsed:.3f}', flush=True)

    def test_real_mdl_public_header_and_separate_registered_internal_header(self):
        reader = BlockModelReader.open(SYNTHETIC_MDL, MDL_PROBE)
        header = reader.probe()
        self.assertEqual(SYNTHETIC_MDL.stat().st_size, 1529)
        self.assertEqual((header['version'], header['model_name'], header['description']),
            ('4.0', 'sso_synthetic.mdl', 'SYNTHETIC ENGINEERING FIXTURE - NOT A RESOURCE MODEL'))
        self.assertEqual(header['record_layout'], 'UNREGISTERED')
        self.assertNotIn('attribute_stream_header', header)
        with self.assertRaisesRegex(OperationRejected, UNREGISTERED) as caught:
            list(reader.scan())
        self.assertIn('native_export_csv', caught.exception.remediation_steps[0])
        registered = struct.pack('<6I', 2, 4, 8, 9, 10, 1).ljust(INTERNAL_HEADER_SIZE, b'\0')
        expected = dict(StoreType=2, StoreTypeSize=4, Cols=8, Rows=9, Levels=10, StoreByLevel=1)
        self.assertEqual(parse_blockmodel_data_header(registered, layout=INTERNAL_LAYOUT, signature_size=21), expected)
        self.assertEqual(mdl_binary_probe(SYNTHETIC_MDL, registered_stream_header=registered)['attribute_stream_header'], expected)
        for raw, layout, size in ((registered[:-1], INTERNAL_LAYOUT, 21), (registered, INTERNAL_LAYOUT, 20),
                                  (registered, 'unknown', 21), (bytes(INTERNAL_HEADER_SIZE), INTERNAL_LAYOUT, 21)):
            with self.assertRaisesRegex(OperationRejected, UNREGISTERED):
                parse_blockmodel_data_header(raw, layout=layout, signature_size=size)
        damaged = self.root / 'damaged.mdl'
        damaged.write_bytes(SYNTHETIC_MDL.read_bytes()[:46])
        with self.assertRaisesRegex(OperationRejected, UNREGISTERED):
            BlockModelReader.open(damaged, MDL_PROBE)

    def test_managed_reader_requires_the_registered_exact_fingerprint(self):
        adapter = Mock(fingerprint='dotnet_bridge_contract@sha256:' + 'a' * 64)
        adapter.scan.return_value = iter([[{'x': 2}]])
        with self.assertRaises(ValueError):
            BlockModelReader.open(SYNTHETIC_MDL, 'dotnet_bridge_contract@sha256:' + 'b' * 64, managed_reader=adapter)
        self.assertEqual(list(BlockModelReader.open(SYNTHETIC_MDL, adapter.fingerprint, managed_reader=adapter).scan(['x'])), [[{'x': 2}]])
        adapter.scan.assert_called_once()


def las_payload(minor, point_format, *, copc=False, wkt=False):
    header = bytearray(375 if minor == 4 else 227)
    length = {0: 20, 8: 38}[point_format]
    header[:4] = b'LASF'
    header[24:26] = bytes((1, minor))
    def vlr(user, record, data):
        return struct.pack('<H16sHH32s', 0, user, record, len(data), b'synthetic') + data

    geokeys = struct.pack('<16H', 1, 1, 0, 3, 3072, 0, 1, 32650, 3076, 0, 1, 9001, 4099, 0, 1, 9001)
    records = vlr(b'LASF_Projection', 2112, b'PROJCRS["Fixture"]\0') if wkt else vlr(b'LASF_Projection', 34735, geokeys)
    if copc:
        metadata = bytearray(160)
        start = len(header) + 54 + len(metadata) + len(records)
        struct.pack_into('<QQ', metadata, 40, start + 3, 32)
        records = vlr(b'copc', 1, metadata) + records
    struct.pack_into('<HII', header, 94, len(header), len(header) + len(records), 2 if copc else 1)
    struct.pack_into('<BHI', header, 104, point_format | (128 if copc else 0), length, 2 if minor == 2 else 0)
    struct.pack_into('<12d', header, 131, .5, .5, .5, 10, 20, 30, 12, 11, 24, 22, 36, 33)
    if minor == 4:
        struct.pack_into('<Q', header, 247, 2)
    rows = []
    for factor in (1, 2):
        row = bytearray(length)
        struct.pack_into('<iiiH', row, 0, 2 * factor, 4 * factor, 6 * factor, 42)
        if point_format == 0:
            struct.pack_into('<BBbBH', row, 14, 0b01010001, 0b01100101, -3, 1, 12)
        else:
            struct.pack_into('<BBBBhHdHHHH', row, 14, 0x41, 0x21, 13, 0, 500, 12, 3.0, 11, 22, 33, 44)
        rows.append(row)
    return bytes(header) + records + (b'LAZ' + bytes(32) if copc else b''.join(rows))


class PointCloudTests(WorkspaceTest, unittest.TestCase):
    def test_las_12_and_14_xyz_record_fields_crs_and_inclusive_spatial_filter(self):
        for minor, point_format in ((2, 0), (4, 8)):
            path = self.root / f'las1{minor}.las'
            path.write_bytes(las_payload(minor, point_format, wkt=minor == 4))
            units = {'horizontal_unit': 'm', 'vertical_unit': 'm'} if minor == 4 else {}
            cloud = PointCloudReader.open(path, **units)
            self.assertEqual((cloud.header.version, cloud.header.point_format, cloud.header.count), (f'1.{minor}', point_format, 2))
            self.assertEqual((cloud.header.horizontal_unit, cloud.header.vertical_unit), ('m', 'm'))
            self.assertEqual(cloud.header.crs, 'EPSG:32650' if minor == 2 else 'PROJCRS["Fixture"]')
            rows, = list(cloud.scan(bounds=((12, 24, 36), (12, 24, 36)), batch_rows=1))
            self.assertEqual(tuple(float(rows[axis][0]) for axis in 'xyz'), (12, 24, 36))
            self.assertEqual(int(rows['intensity'][0]), 42)
            self.assertEqual(int(rows['classification'][0]), 5 if minor == 2 else 13)
            self.assertEqual(int(rows['number_of_returns'][0]), 2 if minor == 2 else 4)
            if minor == 4:
                self.assertEqual(tuple(int(rows[key][0]) for key in ('red', 'green', 'blue', 'nir')), (11, 22, 33, 44))
                self.assertEqual(float(rows['scan_angle'][0]), 3.0)
            with self.assertRaises(ValueError):
                list(cloud.scan(projection=['missing']))
            with self.assertRaises(ValueError):
                list(cloud.scan(bounds=((13, 24, 36), (12, 24, 36))))
        with self.assertRaisesRegex(ValueError, 'conflict'):
            PointCloudReader.open(self.root / 'las12.las', horizontal_unit='ft')

    def test_copc_header_detection_truncation_and_signed_cms(self):
        path = self.root / 'cloud.laz'
        encoded = las_payload(4, 8, copc=True)
        path.write_bytes(encoded)
        cloud = PointCloudReader.open(path)
        self.assertTrue(cloud.header.copc and cloud.header.compressed)
        with self.assertRaisesRegex(ValueError, 'LAZ/COPC'):
            list(cloud.scan())
        for payload in (encoded[:-1], las_payload(2, 0)[:-1], b'LASF\x00', las_payload(4, 8)[:375]):
            path.write_bytes(payload)
            with self.assertRaises(ValueError):
                PointCloudReader.open(path)
        observed = np.array([[2, 0, 0], [0, -1, 0], [0, 0.02, 0]])
        normals = np.array([[2, 0, 0], [0, 1, 0], [0, 1, 0]])
        result = cms_signed_deviation(observed, np.zeros_like(observed), normals, length_unit='m', tolerance=.05)
        self.assertEqual(tuple(result[key] for key in ('overbreak', 'underbreak', 'within_tolerance', 'minimum', 'maximum')),
                         (1, 1, 1, -1.0, 2.0))
        self.assertAlmostEqual(result['rms'], np.sqrt((4 + 1 + .0004) / 3))
        with self.assertRaises(ValueError):
            cms_signed_deviation(observed, observed, np.zeros_like(observed), length_unit='m')


def collar_database(root):
    path = root / 'drillholes#2020.sqlite'
    rows = [(f'DH{i:04d}', i + .125, -i - .25, i * 2.0, 80.5 + i) for i in range(500)]
    connection = sqlite3.connect(path)
    try:
        connection.execute('CREATE TABLE collar(hole_id TEXT PRIMARY KEY, x REAL, y REAL, z REAL, max_depth REAL)')
        connection.executemany('INSERT INTO collar VALUES (?, ?, ?, ?, ?)', reversed(rows))
        connection.commit()
    finally:
        connection.close()
    return path, rows


class SnapshotTests(WorkspaceTest, unittest.TestCase):
    def test_real_sqlite_uri_500_hole_export_and_every_row_readback(self):
        path, rows = collar_database(self.root)
        fingerprint = hashlib.sha256(path.read_bytes()).digest()
        output = self.root / 'collars.csv'
        snapshot = DrillholeSnapshot.open_sqlite(path)
        with patch('surpac_bridge.sidecar_sql_snapshot.sqlite3.connect', wraps=sqlite3.connect) as connect:
            start = time.perf_counter()
            receipt = snapshot.export_csv(output, batch_rows=37)
            elapsed = time.perf_counter() - start
        uri = connect.call_args.args[0]
        self.assertTrue(uri.endswith('?mode=ro') and '%23' in uri)
        self.assertTrue(connect.call_args.kwargs['uri'])
        self.assertEqual(receipt, dict(rows=500, columns=['hole_id', 'x', 'y', 'z', 'max_depth']))
        with output.open(encoding='utf-8', newline='') as stream:
            reader = csv.reader(stream)
            self.assertEqual(next(reader), receipt['columns'])
            self.assertEqual([(row[0], *map(float, row[1:])) for row in reader], rows)
        self.assertEqual(hashlib.sha256(path.read_bytes()).digest(), fingerprint)
        self.assertFalse(path.with_name(path.name + '-journal').exists())
        with self.assertRaises(FileExistsError):
            snapshot.export_csv(output)
        self.assertEqual(hashlib.sha256(path.read_bytes()).digest(), fingerprint)
        print(f'PHASE2_METRIC sql_holes=500 mode=ro seconds={elapsed:.4f}', flush=True)

    def test_block_dml_ddl_attach_raw_sql_and_reject_driver_detail(self):
        path, rows = collar_database(self.root)
        dialect = SQLiteSnapshot(path)
        with dialect.transaction('collar', ('hole_id', 'x')) as cursor:
            for sql in ('DELETE FROM collar', 'DROP TABLE collar', 'ATTACH DATABASE ":memory:" AS extra',
                        'PRAGMA query_only=OFF', 'SELECT max_depth FROM collar'):
                with self.subTest(statement=sql), self.assertRaises(sqlite3.DatabaseError):
                    cursor.execute(sql)
            self.assertEqual(cursor.execute('SELECT hole_id FROM collar ORDER BY hole_id').fetchone()[0], rows[0][0])
        snapshot = DrillholeSnapshot(dialect)
        with self.assertRaisesRegex(SnapshotError, 'registered'):
            list(snapshot.scan('SELECT * FROM collar'))
        with self.assertRaises(SnapshotError):
            DrillholeSnapshot(dialect, tables={'collars': 'collar; DROP TABLE collar'})
        self.assertEqual(list(snapshot.scan(first_hole="ZZZZ' OR '1'='1")), [])
        connect = Mock(side_effect=RuntimeError('driver-private-configuration'))
        with self.assertRaisesRegex(SnapshotError, 'could not be completed') as caught:
            list(DrillholeSnapshot(PostgreSQLSnapshot(connect)).scan())
        self.assertNotIn('driver-private', str(caught.exception))
        with self.assertRaises(TypeError):
            snapshot.scan(password='input-is-forbidden')

    def test_sqlite_snapshot_stays_stable_across_concurrent_wal_writer(self):
        path, original = collar_database(self.root)
        writer = sqlite3.connect(path)
        try:
            self.assertEqual(writer.execute('PRAGMA journal_mode=WAL').fetchone()[0], 'wal')
            snapshot = DrillholeSnapshot.open_sqlite(path)
            batches = snapshot.scan(batch_rows=100)
            first = next(batches)
            writer.execute('UPDATE collar SET x = -100 WHERE hole_id = ?', ('DH0499',))
            writer.commit()
            self.assertEqual([*first, *(row for batch in batches for row in batch)], original)
            self.assertEqual(list(snapshot.scan(first_hole='DH0499'))[0][0][1], -100)
        finally:
            writer.close()

    def test_postgresql_adapter_configures_snapshot_and_bound_parameters_before_reading(self):
        setup_cursor, cursor, connection = Mock(), Mock(), Mock(autocommit=False)
        connection.cursor.side_effect = [setup_cursor, cursor]
        cursor.fetchmany.side_effect = [[('DH001', 1.0, 2.0, 3.0, 10.0)], []]
        snapshot = DrillholeSnapshot(PostgreSQLSnapshot(lambda: connection))
        self.assertEqual(len(list(snapshot.scan(first_hole='DH001'))), 1)
        setup_cursor.execute.assert_called_once_with('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        self.assertEqual(connection.cursor.call_args.kwargs, dict(name='surpac_drillhole_snapshot'))
        query = cursor.execute.call_args.args
        self.assertIn('WHERE "hole_id" >= %s ORDER BY "hole_id"', query[0])
        self.assertEqual(query[1], ('DH001',))
        connection.rollback.assert_called_once()
        connection.close.assert_called_once()


class Child:
    def __init__(self, launch):
        self.launch = launch
        python_exe = getattr(sys, '_base_executable', sys.executable) or sys.executable
        self.process = subprocess.Popen([python_exe, '-I', '-c',
            'from pathlib import Path; from time import sleep; Path("ready").touch(); sleep(60)'], cwd=launch.workspace,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))

    def wait_ready(self, timeout):
        deadline = time.monotonic() + timeout
        while self.is_alive() and time.monotonic() < deadline:
            if (self.launch.workspace / 'ready').exists():
                return True
            time.sleep(.01)
        return False

    def is_alive(self):
        return self.process.poll() is None

    def destroy(self, timeout):
        if self.is_alive():
            self.process.kill()
        self.process.wait(timeout)


class WarmPoolTests(WorkspaceTest, unittest.TestCase):
    def test_explicit_prewarm_fills_clean_slots_within_licence_limit(self):
        processes = []

        def launch(spec):
            process = Child(spec)
            processes.append(process)
            self.addCleanup(process.destroy, 2)
            return process

        pool = WarmPoolSupervisor(self.root, launch, licence_limit=2, gemcom_probe=lambda: True)
        self.addCleanup(pool.close)
        times = pool.prewarm(2, timeout_sec=5)
        self.assertEqual(len(times), 2)
        self.assertTrue(all(value > 0 for value in times))
        self.assertEqual(pool.status()['idle'], 2)
        with self.assertRaises(ValueError):
            pool.prewarm(3)
        pool.close()
        self.assertTrue(all(not process.is_alive() for process in processes))

    def test_real_benign_process_clean_reuse_dirty_retirement_idle_scale_to_zero_and_licence(self):
        launches = []
        probe = Mock(return_value=True)

        def launch(spec):
            self.assertEqual(list(spec.workspace.iterdir()), [])
            self.assertEqual(spec.argv, ('-nosplash', '-noddraw'))
            self.assertTrue(spec.private)
            self.assertEqual(spec.workspace.parent, self.root)
            child = Child(spec)
            launches.append(child)
            self.addCleanup(child.destroy, 2)
            return child

        pool = WarmPoolSupervisor(self.root, launch, licence_limit=1, gemcom_probe=probe, idle_timeout_sec=.15)
        self.addCleanup(pool.close)
        with pool.acquire(timeout_sec=3) as first:
            first_process, first_path = first.child, first.workspace
            self.assertGreater(first.acquire_to_ready_ms, 0)
            self.assertFalse(first.reused)
            with self.assertRaises(WarmPoolError):
                pool.acquire(timeout_sec=.02)
        with pool.acquire(timeout_sec=2) as reader:
            self.assertTrue(reader.reused)
            self.assertIs(reader.child, first_process)
        with pool.acquire(timeout_sec=2, mode='write') as writer:
            self.assertTrue(writer.reused)
            self.assertIs(writer.child, first_process)
            (writer.workspace / 'changed').touch()
        self.assertFalse(first_process.is_alive())
        self.assertFalse(first_path.exists())
        with pool.acquire(timeout_sec=3) as replacement:
            second_process = replacement.child
            self.assertIsNot(second_process, first_process)
            self.assertFalse(replacement.reused)
        deadline = time.monotonic() + 2
        while pool.status()['processes'] and time.monotonic() < deadline:
            time.sleep(.02)
        self.assertEqual(pool.status()['processes'], 0)
        self.assertFalse(second_process.is_alive())
        self.assertEqual(len(launches), 2)
        self.assertEqual(probe.call_count, 2)
        probe.return_value = False
        with self.assertRaisesRegex(WarmPoolError, 'GemcomSharedMemoryDSCheck'):
            pool.acquire(timeout_sec=.1)
        self.assertEqual(pool.status()['processes'], 0)

    def test_unconfirmed_process_exit_quarantines_dirty_slot_until_reaped(self):
        process = Mock()
        process.wait_ready.return_value = True
        alive = [True]
        process.is_alive.side_effect = lambda: alive[0]

        def destroy(_timeout):
            if process.destroy.call_count == 1:
                raise RuntimeError('simulated destroy failure')
            alive[0] = False

        process.destroy.side_effect = destroy
        pool = WarmPoolSupervisor(self.root, lambda launch: process, licence_limit=1, gemcom_probe=lambda: True,
                                  destroy_timeout_sec=.15)
        self.addCleanup(pool.close)
        lease = pool.acquire()
        lease.mark_dirty()
        with self.assertRaisesRegex(WarmPoolError, 'quarantined'):
            lease.release()
        self.assertEqual(pool.status()['quarantined'], 1)
        with self.assertRaises(WarmPoolError):
            pool.acquire(timeout_sec=.02)
        deadline = time.monotonic() + 2
        while pool.status()['processes'] and time.monotonic() < deadline:
            time.sleep(.02)
        self.assertEqual(pool.status()['processes'], 0)
        self.assertFalse(alive[0])


if __name__ == '__main__':
    unittest.main()
