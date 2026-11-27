"""Phase 0 regression and fault-injection tests without a native GUI."""
from __future__ import annotations

import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
import ctypes
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import random
import socket
import sys
import tempfile
import threading
import unittest
from unittest.mock import AsyncMock, MagicMock, Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'tools')]

from surpac_bridge import PRODUCT_VERSION, commit_boundary, native_lock, session
from surpac_bridge.isolated_transport import ExecutionUnavailable, IsolatedCallCancelled, IsolatedConnection
from surpac_bridge.native_functions import NativeFunctionService, pending_function

import agent_mcp
import isolated_mcp


class NativeLockBoundaryTests(unittest.TestCase):
    @unittest.skipUnless(os.name == 'nt', 'Windows exclusive file handles')
    def test_two_reconcilers_cannot_delete_a_replacement_lock(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'tests') as tmp:
            root = Path(tmp)
            path = root / 'runs/.native.lock'
            owner = dict(run_id='run', token='old')
            replacement = dict(run_id='run', token='new')
            native_lock.acquire_native_lock(root, owner)
            at_delete, allow_delete = threading.Event(), threading.Event()
            delete = native_lock._mark_lock_for_deletion

            def gated_delete(kernel, handle):
                at_delete.set()
                if not allow_delete.wait(5):
                    raise AssertionError('The second reconciler did not finish')
                return delete(kernel, handle)

            with patch.object(native_lock, '_mark_lock_for_deletion', side_effect=gated_delete) as disposition:
                with ThreadPoolExecutor(max_workers=1) as pool:
                    first = pool.submit(native_lock.release_native_lock, root, 'run', 'old')
                    try:
                        self.assertTrue(at_delete.wait(5))
                        self.assertFalse(native_lock.release_native_lock(root, 'run', 'old'))
                        with self.assertRaises(PermissionError):
                            path.unlink()
                    finally:
                        allow_delete.set()
                    self.assertTrue(first.result(timeout=5))
                disposition.assert_called_once()
            native_lock.acquire_native_lock(root, replacement)
            self.assertFalse(native_lock.release_native_lock(root, 'run', 'old'))
            self.assertEqual(json.loads(path.read_bytes()), replacement)
            self.assertTrue(native_lock.release_native_lock(root, 'run', 'new'))
            self.assertFalse(native_lock.release_native_lock(root, 'run', 'new'))

    def test_malformed_owner_is_preserved_and_large_owner_is_read(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'tests') as tmp:
            root = Path(tmp)
            path = root / 'runs/.native.lock'
            path.parent.mkdir()
            for raw in (b'{"run_id":', b'[]', b'\xff'):
                with self.subTest(raw=raw):
                    path.write_bytes(raw)
                    with self.assertRaises(ValueError):
                        native_lock.release_native_lock(root, 'run')
                    self.assertEqual(path.read_bytes(), raw)
            path.unlink()
            native_lock.acquire_native_lock(root, dict(run_id='run', note='x' * 8192))
            self.assertTrue(native_lock.release_native_lock(root, 'run'))


class WorkspacePublicationTests(unittest.TestCase):
    def test_publication_is_a_serialized_exact_cas_and_copies_real_bytes(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'tests') as tmp:
            base = Path(tmp)
            source = base / 'source'
            source.mkdir()
            (source / 'section.str').write_bytes(b'frozen')
            pub = commit_boundary.WorkspaceGenerationPublisher(base / 'publication')
            self.assertFalse(pub.publish(1, 0))
            self.assertFalse(pub.publish(2, 1))
            first = pub.create_generation(source, 1)
            start = threading.Barrier(2)

            def reconcile():
                contender = commit_boundary.WorkspaceGenerationPublisher(pub.root)
                start.wait(3)
                return contender.publish(1, 0)

            with ThreadPoolExecutor(max_workers=2) as pool:
                calls = [pool.submit(reconcile) for _ in range(2)]
                self.assertCountEqual([call.result(timeout=8) for call in calls], [False, True])
            second = pub.create_generation(first, 2)
            (second / 'section.str').write_bytes(b'new copy')
            for previous in (source, first):
                self.assertEqual((previous / 'section.str').read_bytes(), b'frozen')
                self.assertFalse(os.path.samefile(previous / 'section.str', second / 'section.str'))
            self.assertFalse(pub.publish(2, 0))
            self.assertFalse(pub.publish(3, 1))
            self.assertTrue(pub.publish(2, 1))
            self.assertFalse(pub.publish(1, 0))
            self.assertEqual(pub.current_generation, 2)

    def test_failed_replace_leaves_the_previous_json_and_cleans_the_temp(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'tests') as tmp:
            path = Path(tmp) / 'state.json'
            commit_boundary.atomic_write_json(path, {'state': 'PREPARED'})
            with patch.object(commit_boundary.os, 'replace', side_effect=OSError('interrupted replace')):
                with self.assertRaisesRegex(OSError, 'interrupted replace'):
                    commit_boundary.atomic_write_json(path, {'state': 'DISPATCHING'})
            self.assertEqual(json.loads(path.read_bytes()), {'state': 'PREPARED'})
            self.assertEqual(list(path.parent.iterdir()), [path])


class FunctionCommitTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=ROOT / 'tests')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.cwd = self.root / 'runs/copy'
        self.cwd.mkdir(parents=True)
        catalogue = self.root / 'sysdefaults.ssi'
        catalogue.write_text('"_FUNCTION.CREATE DTM._FORM.frm00126.0._FIELD.location" LAST_VALUE\n',
                             encoding='utf8')
        self.catalogue_hash = hashlib.sha256(catalogue.read_bytes()).hexdigest()
        self.identity = session.SessionIdentity('prepared-fixture', 77, 100, 'test.exe', '2020', 5000)
        self.command = self.root / 'runs/java-controls/owner/functions/one/command.json'
        controls = Mock()
        controls._directory.return_value = self.root / 'runs/java-controls/owner'
        controls._serial.return_value = threading.RLock()
        self.service = NativeFunctionService(self.root, controls, catalogue)
        binding = {'cwd': str(self.cwd), 'identity': asdict(self.identity)}
        instance = patch('surpac_bridge.native_functions.owned_binding',
                         return_value=(binding, {'java_accessibility_enabled': True}))
        instance.start()
        self.addCleanup(instance.stop)

    def open(self):
        return self.service.open('owner', 'one', 'CREATE DTM', self.catalogue_hash)

    def join(self):
        thread = self.service._threads['owner', 'one']
        thread.join(5)
        self.assertFalse(thread.is_alive())

    def test_pre_send_validation_fault_never_marks_submission_and_frees_function_slot(self):
        def fail(identity):
            record = json.loads(self.command.read_bytes())
            self.assertEqual(record['commit_state'], 'PREPARED')
            self.assertIs(record['native_submitted'], False)
            raise session.SessionIdentityError('fixture before send')

        with patch.object(session, '_validate_identity', side_effect=fail), \
                patch.object(session.socket, 'socket') as socket_factory:
            returned = self.open()
            self.assertEqual(returned['commit_state'], 'PREPARED')
            self.join()
        socket_factory.assert_not_called()
        record = self.service.get('owner', 'one')
        self.assertEqual((record['state'], record['commit_state'], record['native_submitted']),
                         ('FAILED', 'NOT_SUBMITTED', False))
        self.assertIn('fixture before send', record['error'])
        self.assertFalse(pending_function(self.root, 'owner'))
        self.assertEqual(self.open(), record)

    def test_dispatch_marker_is_written_before_send_failure_and_ids_do_not_replay(self):
        channel = MagicMock()
        channel.__enter__.return_value = channel

        def fail(payload):
            record = json.loads(self.command.read_bytes())
            self.assertEqual(record['commit_state'], 'DISPATCHING')
            self.assertIs(record['native_submitted'], True)
            raise OSError('fixture fault during send')

        channel.sendall.side_effect = fail
        with patch.object(session.socket, 'socket', return_value=channel), \
                patch.object(session, '_validate_identity'), \
                patch.object(session, '_listener_owner_pids', return_value={77}), \
                patch('surpac_bridge.native_functions._process_identity', return_value=(77, 100, 'test.exe')):
            self.open()
            self.join()
            record = self.open()
            self.assertEqual((record['state'], record['commit_state'], record['native_submitted']),
                             ('UNKNOWN', 'OUTCOME_UNKNOWN', True))
            self.assertIn('fixture fault during send', record['error'])
        channel.sendall.assert_called_once()
        self.assertTrue(pending_function(self.root, 'owner'))

    def test_large_inventory_reuses_unchanged_digest_and_rehashes_unstable_reads(self):
        path = self.cwd / 'section.str'
        source = b'first' * 350_000
        changed = b'new' * 640_000
        path.write_bytes(source)
        with patch('surpac_bridge.file_fingerprints.hashlib.file_digest', wraps=hashlib.file_digest) as digest:
            first = self.service._files(self.cwd)
            self.assertEqual(first, self.service._files(self.cwd))
            path.write_bytes(changed)
            second = self.service._files(self.cwd)
            self.assertEqual(digest.call_count, 2)
        self.assertEqual(first[path.name]['sha256'], hashlib.sha256(source).hexdigest())
        self.assertEqual(second[path.name], {'artifact': 'runs/copy/section.str',
                                            'bytes': len(changed), 'sha256': hashlib.sha256(changed).hexdigest()})

        actual_digest = hashlib.file_digest
        path.write_bytes(b'about to change')

        def interrupt_read(stream, algorithm):
            value = actual_digest(stream, algorithm)
            if path.stat().st_size != len(changed):
                path.write_bytes(changed)
            return value

        with patch('surpac_bridge.file_fingerprints.hashlib.file_digest', side_effect=interrupt_read) as digest:
            self.assertEqual(self.service._files(self.cwd), second)
            self.assertEqual(digest.call_count, 2)


class DepositCommitTests(unittest.TestCase):
    def setUp(self):
        from deposit_workflow import DepositEngine

        temporary = tempfile.TemporaryDirectory(dir=ROOT / 'tests')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.engine = DepositEngine(self.root)

    def make_run(self, name, **job):
        directory = self.engine.run_path(name)
        directory.mkdir(parents=True)
        commit_boundary.atomic_write_json(directory / 'plan.json', {
            'input_files': {}, 'mutable_native_inputs': [], 'implementation_sha256': {},
            'request': {'profile_id': 'fixture'}, 'profile_sha256': 'fixture', 'mesh_source': None})
        plan_hash = hashlib.sha256((directory / 'plan.json').read_bytes()).hexdigest()
        record = {'state': 'RUNNING', 'lock_token': 'old-token', 'plan_sha256': plan_hash, **job}
        commit_boundary.atomic_write_json(directory / 'job.json', record)
        return directory, record

    def test_terminal_disk_record_reclaims_same_owner_after_crash(self):
        states = {'SUCCEEDED': 'completed', 'VERIFICATION_FAILED': 'completed',
                  'FAILED': 'failed', 'CANCELLED': 'cancelled'}
        lock = self.root / 'runs/.native.lock'
        for expected, receipt_state in states.items():
            with self.subTest(state=expected):
                run, _ = self.make_run(expected.lower())
                (run / 'native_receipt.tsv').write_text(f'state\t{receipt_state}\n', encoding='utf8')
                native_lock.acquire_native_lock(self.root, dict(run_id=run.name, token='old-token'))
                verifier = {'return_value': {'output_sha256': {}, 'result': {'ok': True}}}
                if expected == 'VERIFICATION_FAILED':
                    verifier = {'side_effect': ValueError('fixture output failed verification')}
                with patch('deposit_workflow.verify_native', **verifier) as verify:
                    with patch('deposit_workflow.release_native_lock', side_effect=SystemExit('fixture crash')):
                        with self.assertRaisesRegex(SystemExit, 'fixture crash'):
                            self.engine.status(run.name)
                    self.assertEqual(json.loads((run / 'job.json').read_bytes())['state'], expected)
                    self.assertTrue(lock.exists())
                    self.assertEqual(self.engine.status(run.name)['state'], expected)
                    self.assertFalse(lock.exists())
                    self.assertEqual(verify.call_count, int(receipt_state == 'completed'))
                native_lock.acquire_native_lock(self.root, dict(run_id=run.name, token='new-token'))
                self.assertEqual(self.engine.status(run.name)['state'], expected)
                self.assertEqual(json.loads(lock.read_bytes())['token'], 'new-token')
                native_lock.release_native_lock(self.root, run.name, 'new-token')

    @unittest.skipUnless(os.name == 'nt', 'Windows process generations')
    def test_pid_reuse_is_unknown_and_historical_pid_only_records_are_readable(self):
        pid = os.getpid()
        start = commit_boundary.read_process_start_time(pid)
        self.assertIsNotNone(start)
        self.assertIs(commit_boundary.process_generation_alive(pid, start), True)
        self.assertIs(commit_boundary.process_generation_alive(pid, start - 1), False)
        run, job = self.make_run('recycled-pid', pid=pid, pid_start_time=start - 1)
        native_lock.acquire_native_lock(self.root, dict(run_id=run.name, token=job['lock_token']))
        self.assertEqual(self.engine.status(run.name)['state'], 'UNKNOWN_REQUIRES_RECONCILIATION')
        self.assertTrue((self.root / 'runs/.native.lock').exists())
        del job['pid_start_time']
        commit_boundary.atomic_write_json(run / 'job.json', job)
        self.assertEqual(self.engine.status(run.name)['state'], 'RUNNING')

    @unittest.skipUnless(os.name == 'nt', 'Windows process generations')
    def test_submit_pins_launch_generation_and_reentry_picks_up_the_marker(self):
        import course_replay

        run, prepared = self.make_run('launch', state='PREPARED')
        fixture = self.root / 'surpac2.exe'
        fixture.write_bytes(b'fixture executable is never launched')
        plan = json.loads((run / 'plan.json').read_bytes())
        plan['native_exe_sha256'] = hashlib.sha256(fixture.read_bytes()).hexdigest()
        commit_boundary.atomic_write_json(run / 'plan.json', plan)
        prepared['plan_sha256'] = hashlib.sha256((run / 'plan.json').read_bytes()).hexdigest()
        commit_boundary.atomic_write_json(run / 'job.json', prepared)
        pid = os.getpid()
        start = commit_boundary.read_process_start_time(pid)
        child = Mock(pid=pid, poll=Mock(return_value=None), desktop_name='fixture-desktop')
        with patch.object(course_replay, 'EXE', fixture), \
                patch.object(course_replay, 'launch_surpac', return_value=child) as start_child, \
                patch.object(self.engine, 'read_profile'):
            job = self.engine.submit({'run_id': run.name, 'plan_sha256': prepared['plan_sha256']})
        start_child.assert_called_once()
        self.assertEqual(job['state'], 'RUNNING', job.get('error'))
        launch = json.loads((run / 'launch.json').read_bytes())
        self.assertEqual((launch['pid'], launch['pid_start_time']), (pid, start))
        self.assertEqual((job['pid'], job['pid_start_time']), (pid, start))
        recovered = {**job, 'state': 'LAUNCHING'}
        del recovered['pid'], recovered['pid_start_time']
        commit_boundary.atomic_write_json(run / 'job.json', recovered)
        actual = self.engine.status(run.name)
        self.assertEqual((actual['state'], actual['pid'], actual['pid_start_time']), ('RUNNING', pid, start))


class NativeSourceBoundaryTests(unittest.TestCase):
    def compile_scl(self, program):
        from surpac_bridge.native_scl_program import compile_program

        source = dict(document_id='Content/Surpac/scl/fixture.htm', source_sha256='0' * 64,
                      text=('SclSystemOption SclSetWorkingDirectory SclGetId SclGetActiveViewport '
                            'SclCreateSwa SclSwaSaveStringFile SclFixtureOutput SclOpenDatabase'))
        return compile_program(program, [source], ROOT / 'tests', '::surpac_scl_' + '0' * 20)['script']

    def test_global_native_operations_and_known_text_reference_are_refused(self):
        for name in ('SclSystemOption', 'SclSetWorkingDirectory'):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, 'script/global'):
                self.compile_scl([{'id': 'global', 'command': name}])
        initial = [
            {'id': 'viewport', 'command': 'SclGetActiveViewport', 'args': [{'out': 'view'}]},
            {'id': 'label', 'receiver': {'ref': 'view'}, 'method': 'SclGetId', 'store_result': 'name'},
        ]
        with self.assertRaisesRegex(ValueError, 'checked literals or native object handles'):
            self.compile_scl(initial + [{'id': 'save', 'command': 'SclSwaSaveStringFile',
                                        'args': [{'ref': 'name'}]}])
        with self.assertRaisesRegex(ValueError, 'literal local DDB/SDB'):
            self.compile_scl(initial + [{'id': 'open', 'command': 'SclOpenDatabase',
                                        'args': [{'out': 'database'}, {'ref': 'name'}]}])

    def test_sensitive_native_calls_validate_dynamic_refs_and_accept_real_handles(self):
        import tkinter

        tcl = tkinter.Tcl()
        tcl.eval('namespace eval ::fixture {}; proc ::fixture::layer.0 {} {return 0}')
        tcl.eval('proc SclFixtureOutput {name} {upvar #0 $name v; set v $::fixture_value; return 0}')
        tcl.eval('proc SclSwaSaveStringFile {layer path} {incr ::save_calls; return 0}')
        program = [
            {'id': 'produce', 'command': 'SclFixtureOutput', 'args': [{'out': 'layer'}]},
            {'id': 'save', 'command': 'SclSwaSaveStringFile', 'args': [{'ref': 'layer'}, 'fixture.str']},
        ]
        compiled = self.compile_scl(program)
        tcl.setvar('::save_calls', 0)
        for invalid in ('unchecked-file.str', '::fixture::unregistered.0'):
            tcl.setvar('::fixture_value', invalid)
            receipt = json.loads(tcl.eval(compiled))
            self.assertEqual(receipt['program_state'], 'API_ERROR')
            self.assertIs(receipt['steps'][-1]['native_invoked'], False)
        self.assertEqual(int(tcl.getvar('::save_calls')), 0)
        tcl.setvar('::fixture_value', '::fixture::layer.0')
        self.assertEqual(json.loads(tcl.eval(compiled))['program_state'], 'SUCCEEDED')
        self.assertEqual(int(tcl.getvar('::save_calls')), 1)

    def test_unrelated_form_refused_and_official_help_link_accepts_only_its_command(self):
        from surpac_bridge.help_library import HelpLibrary
        from surpac_bridge.installed_forms import load_form
        from surpac_bridge.native_parameter_sources import load_parameter_specs

        with tempfile.TemporaryDirectory(dir=ROOT / 'tests') as tmp:
            root = Path(tmp)
            forms, help_root = root / 'forms', root / 'help'
            forms.mkdir()
            (help_root / 'Data').mkdir(parents=True)
            (help_root / 'Content').mkdir(parents=True)
            (forms / 'Root.tcl').write_text('GuidoForm root {\n-help_id 12\nGuidoField sample {}\n}', encoding='utf8')
            _, receipt = load_form(forms, 'Forms/Root.tcl')
            source = {key: receipt[key] for key in ('document_id', 'source_sha256')}
            with self.assertRaisesRegex(ValueError, 'no documented association'):
                load_parameter_specs(root, 'EXISTING NATIVE COMMAND', source, forms_dir=forms)
            _, normalized = load_parameter_specs(root, 'ROOT', source, forms_dir=forms)
            self.assertEqual(normalized['association'], 'EXACT_NORMALISED_FORM_FILENAME')
            (help_root / 'Data/Alias.xml').write_text('<Aliases><Map ResolvedId="12" Link="root.htm"/></Aliases>')
            page = help_root / 'Content/root.htm'
            page.write_text('<p>Function Name: EXISTING NATIVE COMMAND</p>', encoding='utf8')
            library = HelpLibrary(root, help_root, version='Surpac 2020')
            specs, proof = load_parameter_specs(root, 'EXISTING NATIVE COMMAND', source,
                                                forms_dir=forms, library=library)
            self.assertIn('sample', specs['forms']['root'])
            self.assertEqual(proof['association'], 'OFFICIAL_HELP_ID_COMMAND_LINK')
            page.write_text('<p>Function Name: ANOTHER COMMAND</p>', encoding='utf8')
            with self.assertRaisesRegex(ValueError, 'no documented association'):
                load_parameter_specs(root, 'EXISTING NATIVE COMMAND', source, forms_dir=forms, library=library)


class IsolatedTransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_queue_full_queued_cancel_and_started_shield(self):
        from mcp.types import CallToolResult

        identity = dict(worker_epoch='fixture-epoch', worker_machine_id='fixture-machine')
        started, proceed, finished, enqueued = (asyncio.Event() for _ in range(4))
        calls = []

        class Guest:
            async def call_tool(self, name, arguments):
                if name == 'surpac_get_capabilities':
                    return CallToolResult(content=[], structuredContent={'execution_boundary': identity})
                calls.append(name)
                if name == 'active':
                    started.set()
                    await proceed.wait()
                    finished.set()
                return CallToolResult(content=[])

        @asynccontextmanager
        async def session_factory(root, config):
            yield Guest()

        connection = IsolatedConnection(ROOT, session_factory=session_factory, max_queue_size=1)
        self.addAsyncCleanup(connection.close)
        put = connection.queue.put_nowait

        def notice_queued(item):
            put(item)
            if item is not None and item.name == 'queued':
                enqueued.set()

        with patch.object(connection, '_preflight', AsyncMock(return_value=({}, identity))), \
                patch.object(connection.queue, 'put_nowait', side_effect=notice_queued):
            active = asyncio.create_task(connection.call('active', {}))
            try:
                await asyncio.wait_for(started.wait(), 3)
                queued = asyncio.create_task(connection.call('queued', {}))
                await asyncio.wait_for(enqueued.wait(), 3)
                with self.assertRaises(ExecutionUnavailable) as full:
                    await connection.call('overflow', {})
                self.assertEqual(full.exception.state, 'NOT_SUBMITTED')
                queued.cancel()
                with self.assertRaises(IsolatedCallCancelled) as cancelled:
                    await queued
                self.assertEqual(cancelled.exception.state, 'NOT_SUBMITTED')
                active.cancel()
                with self.assertRaises(IsolatedCallCancelled) as detached:
                    await active
                self.assertEqual(detached.exception.state, 'OUTCOME_UNKNOWN')
                self.assertFalse(finished.is_set())
            finally:
                proceed.set()
            await asyncio.wait_for(connection.queue.join(), 3)
            self.assertTrue(finished.is_set())
            await connection.call('next', {})
            self.assertEqual(calls, ['active', 'next'])

    async def test_controller_reports_current_version_and_stores_only_image_summary(self):
        from mcp.types import CallToolResult, ImageContent, TextContent
        from PIL import Image
        from surpac_bridge.commit_boundary import atomic_write_json

        with tempfile.TemporaryDirectory(dir=ROOT / 'tests') as tmp:
            root = Path(tmp)
            artifact = 'runs/view.png'
            path = root / 'isolated/worker' / artifact
            path.parent.mkdir(parents=True)
            rgb = random.Random(13).randbytes(512 * 512 * 3)
            Image.frombytes('RGB', (512, 512), rgb).save(path)
            png = path.read_bytes()
            digest = hashlib.sha256(png).hexdigest()
            encoded = base64.b64encode(png).decode('ascii')
            self.assertGreater(len(encoded), 1_000_000)
            wire = CallToolResult(content=[TextContent(type='text', text='view'),
                ImageContent(type='image', mimeType='image/png', data=encoded)],
                structuredContent={'image': {'artifact': artifact, 'sha256': digest}})
            connection = AsyncMock()
            connection.call.return_value = wire
            controller = isolated_mcp.ControllerMCP(root, connection=connection)
            written = []

            def track_states(path, record):
                atomic_write_json(path, record)
                written.append(json.loads(path.read_bytes())['state'])

            with patch.object(isolated_mcp, 'execution_status', return_value={}), \
                    patch.object(isolated_mcp, 'atomic_write_json', side_effect=track_states):
                capabilities = await controller.call_tool('surpac_get_capabilities', {})
                self.assertEqual(capabilities.structuredContent['version'], PRODUCT_VERSION)
                returned = await controller.call_tool('surpac_read_image_artifact', {
                    'params': {'artifact': artifact, 'expected_sha256': digest}})
            self.assertEqual(returned, wire)
            self.assertEqual(written, ['NOT_SUBMITTED', 'SUBMITTING', 'RETURNED'])
            receipt, = (root / 'runs/isolated-calls').glob('*.json')
            self.assertLess(receipt.stat().st_size, 4096)
            content = json.loads(receipt.read_bytes())['result']['content']
            self.assertEqual(content[0], {'type': 'text', 'text': 'view'})
            self.assertEqual(content[1], {'mimeType': 'image/png', 'bytes': len(png), 'sha256': digest})


class SessionTransportTests(unittest.TestCase):
    def test_executable_sha_cache_invalidates_on_size_mtime_and_file_identity(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'tests') as tmp:
            exe = Path(tmp) / 'fixture.exe'
            exe.write_bytes(b'first executable')
            with patch('surpac_bridge.file_fingerprints.hashlib.file_digest', wraps=hashlib.file_digest) as digest:
                original = session._sha256_file(exe)
                self.assertEqual(original, session._sha256_file(exe))
                self.assertEqual(digest.call_count, 1)
                exe.write_bytes(b'new content changes the size')
                self.assertEqual(session._sha256_file(exe), hashlib.sha256(exe.read_bytes()).hexdigest())
                stat = exe.stat()
                os.utime(exe, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
                session._sha256_file(exe)
                replacement = exe.with_suffix('.replacement')
                data = b'x' * stat.st_size
                replacement.write_bytes(data)
                pinned = exe.stat()
                os.utime(replacement, ns=(pinned.st_atime_ns, pinned.st_mtime_ns))
                replacement.replace(exe)
                self.assertEqual(session._sha256_file(exe), hashlib.sha256(data).hexdigest())
                self.assertEqual(digest.call_count, 4)

    def test_request_parses_byte_frames_before_decoding_diagnostics(self):
        client = session.NativeSessionClient(session.SessionIdentity('wire', 77, 100, 'test.exe', '2020', 5000))
        channel = MagicMock()
        channel.__enter__.return_value = channel
        with patch.object(session.socket, 'socket', return_value=channel), \
                patch.object(session, '_validate_identity'), patch.object(session, '_listener_owner_pids', return_value={77}):
            for encoding, body, expected in (
                ('cp1252', b'37\xb0', '37°'),
                ('cp1252', '37°'.encode(), '37°'),
                ('ascii', '诊断'.encode('cp936'), '诊断'),
                ('ascii', b'\xff', r'\xff'),
            ):
                with self.subTest(encoding=encoding, body=body):
                    channel.recv.side_effect = [b'TCLRESULT', b'BEGIN\n' + body, b'TCLRESULTEND\n', b'']
                    with patch.object(session.locale, 'getpreferredencoding', return_value=encoding):
                        self.assertEqual(client.request('set result 0'), 'TCLRESULTBEGIN\n' + expected + 'TCLRESULTEND\n')
            for payload in (b'', b'not framed', b'TCLRESULTBEGIN\ntruncated', b'TCLRESULTEND\n'):
                with self.subTest(payload=payload):
                    channel.recv.side_effect = [payload, b'']
                    with self.assertRaises(session.SessionProtocolError):
                        client.request('set result 0')

    @unittest.skipUnless(os.name == 'nt', 'Windows TCP table layout')
    def test_listener_bindings_preserve_owner_filter_and_expose_wildcard(self):
        def row(address, port, pid, state=2):
            address = int.from_bytes(socket.inet_aton(address), 'little')
            return session._TcpRowOwnerPid(state, address, socket.htons(port), 0, 0, pid)

        rows = [row('127.0.0.1', 5000, 77), row('0.0.0.0', 5000, 77),
                row('192.0.2.10', 5000, 81), row('0.0.0.0', 5001, 19), row('0.0.0.0', 5000, 20, state=5)]
        table = bytes(ctypes.c_ulong(len(rows))) + b''.join(bytes(value) for value in rows)

        def get_table(buffer, size, *rest):
            ctypes.cast(size, ctypes.POINTER(ctypes.c_ulong))[0] = len(table)
            if buffer is None:
                return 122
            ctypes.memmove(buffer, table, len(table))
            return 0

        iphlpapi = MagicMock()
        iphlpapi.GetExtendedTcpTable.side_effect = get_table
        with patch.object(session.ctypes, 'WinDLL', return_value=iphlpapi):
            self.assertEqual(session._listener_bindings(5000), {('127.0.0.1', 77), ('0.0.0.0', 77), ('192.0.2.10', 81)})
            self.assertEqual(session._listener_owner_pids(5000), {77})
            report = session.inspect_listener_security(5000, 77)
            self.assertTrue(report['owner_matches'])
            self.assertEqual(report['status'], 'WILDCARD_BIND_WARNING')
        with patch.object(session, '_listener_bindings', return_value={('127.0.0.1', 77)}):
            self.assertEqual(session.inspect_listener_security(5000, 77)['status'], 'LOOPBACK_ONLY')


class SqliteSafetyTests(unittest.TestCase):
    def test_wal_version_gate_accepts_only_fixed_release_lines(self):
        from surpac_bridge import sqlite_guard

        for version, fixed in (
            ((3, 44, 5), False), ((3, 44, 6), True), ((3, 45, 1), False),
            ((3, 50, 4), False), ((3, 50, 7), True), ((3, 51, 2), False),
            ((3, 51, 3), True), ((3, 52, 0), True),
        ):
            with self.subTest(version=version), patch.object(sqlite_guard.sqlite3, 'sqlite_version_info', version):
                report = sqlite_guard.sqlite_wal_safety_report()
                self.assertEqual(report['version_info'], list(version))
                self.assertIs(report['safe_for_multi_connection_wal'], fixed)
                self.assertTrue(report['single_writer_required'])
                self.assertEqual(report['recommended_minimum_version'], '3.51.3')
                sqlite_guard.require_wal_safe_sqlite(multi_connection=False)
                if fixed:
                    sqlite_guard.require_wal_safe_sqlite()
                else:
                    with self.assertRaisesRegex(RuntimeError, 'unsafe for multi-connection WAL'):
                        sqlite_guard.require_wal_safe_sqlite()


class AgentToolAnnotationTests(unittest.IsolatedAsyncioTestCase):
    async def test_public_catalog_retains_all_names_and_declares_actual_effects(self):
        legacy = agent_mcp.AgentMCP(profile='legacy')
        exposed = await legacy.list_tools()
        names = sorted(tool.name for tool in exposed)
        self.assertEqual(len(names), 110)
        self.assertEqual(hashlib.sha256(json.dumps(names, separators=(',', ':')).encode()).hexdigest(),
                         'dda1387fcf8c0688608cb613f0b161c000b3984085042a64faad3c61e40c8f92')
        readonly = set("""
            intake_get_capabilities intake_get_templates intake_read_saved surpac_app_catalog
            surpac_controls_get_action surpac_controls_get_launch surpac_describe_tool surpac_function_catalog
            surpac_get_artifact_info surpac_get_capabilities surpac_get_execution_status surpac_get_object_state
            surpac_get_project_recipe surpac_get_project_record surpac_get_session_state surpac_get_task
            surpac_get_workflow surpac_gui_get_object_state surpac_gui_get_session_state surpac_gui_list_sessions
            surpac_gui_query_geometry surpac_gui_read_image_artifact surpac_help_status surpac_list_sessions
            surpac_measure_xyz surpac_native_dialog_get_action surpac_query_geometry surpac_query_view_vertices
            surpac_read_image_artifact surpac_read_text_artifact surpac_trace_mesh_pixel surpac_trace_mesh_ray
            surpac_ui_get_action surpac_verify_measurement_report surpac_verify_surface_envelope
        """.split())
        idempotent_writes = set("""
            surpac_controls_act surpac_module_act surpac_native_dialog_act surpac_plan_from_recipe
            surpac_plan_task surpac_report_blocks surpac_report_measurement surpac_save_project_recipe
            surpac_stage_inputs surpac_stage_mesh_pair surpac_store_project_record surpac_submit_task
        """.split())
        destructive = set("""
            surpac_app_call surpac_apply_change surpac_connect_session surpac_controls_act surpac_controls_end
            surpac_function_open surpac_gui_apply_change surpac_gui_restore_checkpoint surpac_gui_set_view
            surpac_help_index surpac_help_read surpac_help_search surpac_module_act surpac_native_dialog_act
            surpac_native_dialog_end surpac_restore_checkpoint surpac_scl_call surpac_set_view surpac_submit_task
            surpac_ui_act surpac_ui_end surpac_ui_focus
        """.split())
        self.assertTrue((readonly | idempotent_writes | destructive) <= set(names))
        for tool in exposed:
            with self.subTest(tool=tool.name):
                self.assertIs(tool.annotations.readOnlyHint, tool.name in readonly)
                self.assertIs(tool.annotations.idempotentHint, tool.name in (readonly | idempotent_writes))
                self.assertIs(tool.annotations.destructiveHint, tool.name in destructive)
        forwarded = await legacy.gui.list_tools()
        self.assertTrue(all(t.annotations.idempotentHint is False for t in forwarded if not t.annotations.readOnlyHint))

    async def test_capabilities_and_status_report_the_actual_sqlite_runtime(self):
        from surpac_bridge.sqlite_guard import sqlite_wal_safety_report

        expected = sqlite_wal_safety_report()
        legacy = agent_mcp.AgentMCP(profile='legacy')
        for name in ('surpac_get_capabilities', 'surpac_get_execution_status'):
            with self.subTest(name=name):
                value = await legacy.call_tool(name, {})
                self.assertFalse(value.isError)
                self.assertEqual(value.structuredContent['sqlite_runtime'], expected)
