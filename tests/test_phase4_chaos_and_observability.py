"""Deterministic crash, I/O and scheduling faults at the native boundaries."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
import errno
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from mcp.types import CallToolResult
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tools")]

from agent_mcp import AgentMCP
from surpac_bridge import commit_boundary
from surpac_bridge.commit_boundary import (
    COMMITTED, DISPATCHING, NOT_SUBMITTED, OUTCOME_UNKNOWN, VERIFIED_PARTIAL,
    WorkspaceGenerationPublisher, atomic_write_json,
)
from surpac_bridge.isolated_transport import IsolatedCallCancelled, IsolatedConnection
from surpac_bridge.native_lock import acquire_native_lock, release_native_lock
from surpac_bridge.observability import (
    PHASES, CircuitState, ErrorBudgetTracker, NativeCircuitBreaker, NativeCircuitOpen,
    NativeObservability, OperationWatchdog, PhaseSpanRecorder, WatchdogExpired,
)
from surpac_bridge.operation_ledger import DispatchResult, OperationLedger
from surpac_bridge.warm_pool import WarmPoolSupervisor


PARENT = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"
SECRET_PATH = "C:/private/Phase4MineCanary/ore.dtm"
SECRET_COORD, SECRET_GRADE = 454321.987, 19.765431


def make_project(test):
    tmp = tempfile.TemporaryDirectory(dir=ROOT / "tests", prefix="phase4-chaos-")
    test.addCleanup(tmp.cleanup)
    return Path(tmp.name)


def tracer_for(test):
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    test.addCleanup(provider.shutdown)
    return provider.get_tracer("surpac.phase4.tests"), exporter


def publication(root):
    source = root / "source"
    source.mkdir()
    data = source / "ore.str"
    data.write_bytes(b"original ore inventory\x00\xff")
    publisher = WorkspaceGenerationPublisher(root / "publication")
    old = publisher.create_generation(source, 1)
    if not publisher.publish(1, 0):
        raise AssertionError("Fixture did not publish its initial generation")
    data.write_bytes(b"candidate ore inventory\x00\xff")
    return publisher, old, publisher.create_generation(source, 2)


def ir_args(key):
    return dict(session_id="owned", command_id=key, idempotency_key=key,
                program=[dict(id="count", receiver="sclDatabases", method="SclCountItems", args=[])],
                sources=[dict(document_id="installed-scl-reference", source_sha256="1"*64)])


class DurableChaos(unittest.TestCase):
    def setUp(self):
        self.root = make_project(self)

    def crash_worker(self, after_marker):
        script = """
import os, sys
from hashlib import sha256
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from surpac_bridge.commit_boundary import atomic_write_json
from surpac_bridge.operation_ledger import OperationLedger
root = Path(sys.argv[2])
ledger = OperationLedger(root)
r = ledger.reserve("fixture", "workspace.write@1", {"intent": "frozen"}, "same", 1)
r = ledger.begin_dispatch(r["operation_id"], expected_revision=r["revision"])
print(r["operation_id"], flush=True)
""" + after_marker + "\nos._exit(85)\n"
        child = subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", script,
                                str(ROOT / "src"), str(self.root)], capture_output=True,
                               encoding="utf-8", timeout=15, check=False)
        self.assertEqual(child.returncode, 85, child.stderr)
        return child.stdout.strip()

    @unittest.skipUnless(os.name == "nt", "Windows delete handle competition")
    def test_two_reconcilers_delete_only_the_original_lock(self):
        acquire_native_lock(self.root, {"run_id": "original", "token": "owner-a"})
        start = threading.Barrier(2)

        def reconcile(_):
            start.wait(timeout=5)
            return release_native_lock(self.root, "original", "owner-a")

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(list(pool.map(reconcile, range(2))), [True, False])
        successor = {"run_id": "successor", "token": "owner-b"}
        acquire_native_lock(self.root, successor)
        path = self.root / "runs/.native.lock"
        before = path.read_bytes()
        self.assertFalse(release_native_lock(self.root, "original", "owner-a"))
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(json.loads(before), successor)

    def test_killed_after_dispatch_marker_never_replays_the_intent(self):
        key = self.crash_worker("")
        reopened = OperationLedger(self.root)
        persisted = reopened.get(key)
        self.assertEqual(persisted["state"], DISPATCHING)
        self.assertIsNone(persisted["native_submitted"])
        self.assertEqual(reopened.reconcile(key, lambda _: None), persisted)
        retried = reopened.submit("fixture", "workspace.write@1", {"intent": "frozen"}, "same", 1,
                                  executor=lambda _: self.fail("A durable dispatch marker was replayed"))
        self.assertTrue(retried["reused"])
        self.assertEqual(retried["operation_id"], key)

    def test_killed_after_receipt_recovers_one_publication_by_independent_file_read(self):
        publisher, old, candidate = publication(self.root)
        old_bytes, old_pointer = (old / "ore.str").read_bytes(), publisher.pointer.read_bytes()
        key = self.crash_worker("""
payload = (root / "publication/generations/2/ore.str").read_bytes()
atomic_write_json(root / "receipt.json", dict(operation_id=r["operation_id"], expected=1,
                                              successor=2, sha256=sha256(payload).hexdigest()))
""")
        receipt = json.loads((self.root / "receipt.json").read_bytes())
        self.assertEqual(receipt["operation_id"], key)
        self.assertEqual(publisher.pointer.read_bytes(), old_pointer)
        ledger = OperationLedger(self.root)

        def reconcile(record):
            self.assertEqual((record["operation_id"], record["workspace_generation"]), (key, 1))
            self.assertEqual(sha256((candidate / "ore.str").read_bytes()).hexdigest(), receipt["sha256"])
            self.assertTrue(publisher.publish(receipt["successor"], receipt["expected"]))
            return DispatchResult(COMMITTED, {"generation": 2}, "receipt.json")

        recovered = ledger.reconcile(key, reconcile)
        self.assertEqual(recovered["state"], COMMITTED)
        self.assertEqual(ledger.reconcile(key, lambda _: self.fail("Reconciled twice")), recovered)
        self.assertFalse(publisher.publish(2, 1))
        self.assertEqual(publisher.current_generation, 2)
        self.assertEqual((old / "ore.str").read_bytes(), old_bytes)

    def test_enospc_and_read_only_pointer_preserve_all_frozen_bytes(self):
        publisher, old, candidate = publication(self.root)
        paths = (publisher.pointer, old / "ore.str", candidate / "ore.str")
        frozen = {path: path.read_bytes() for path in paths}
        for syscall, failure in (("fsync", OSError(errno.ENOSPC, "synthetic full disk")),
                                 ("replace", PermissionError(errno.EACCES, "synthetic read-only pointer"))):
            with self.subTest(syscall=syscall):
                with patch.object(commit_boundary.os, syscall, side_effect=failure), self.assertRaises(OSError) as raised:
                    publisher.publish(2, 1)
                self.assertEqual(raised.exception.errno, failure.errno)
                self.assertEqual(publisher.current_generation, 1)
                self.assertEqual({path: path.read_bytes() for path in paths}, frozen)
                self.assertEqual(list(publisher.root.glob(".j-*")), [])
        self.assertTrue(publisher.publish(2, 1))
        self.assertEqual(publisher.current_generation, 2)
        self.assertEqual((old / "ore.str").read_bytes(), frozen[old / "ore.str"])

    def test_recorder_exports_all_six_measured_phases_and_clean_cross_host_context(self):
        tracer, exporter = tracer_for(self)
        tick = iter(range(100, 160, 5))
        carrier = {"traceparent": PARENT, "tracestate": f"unsafe={SECRET_GRADE},surpac=phase4",
                   "baggage": SECRET_PATH}
        with PhaseSpanRecorder(tracer, carrier, clock_ns=lambda: next(tick)) as recorder:
            for name in PHASES:
                with recorder.phase(name, {"mode": "write", "path": SECRET_PATH, "grade": SECRET_GRADE,
                                           "coordinates": [SECRET_COORD], "result": {"value": SECRET_COORD}}):
                    pass
            outgoing = recorder.headers()
        self.assertEqual(set(outgoing), {"traceparent", "tracestate"})
        self.assertEqual(outgoing["tracestate"], "surpac=phase4")
        self.assertEqual(outgoing["traceparent"].split("-")[1], PARENT.split("-")[1])
        with PhaseSpanRecorder(tracer, outgoing) as other:
            with other.phase("independent_verify", {"mode": str(SECRET_GRADE)}):
                pass
        spans = exporter.get_finished_spans()
        first, second = [span for span in spans if span.name == "surpac.operation"]
        self.assertEqual(first.parent.span_id, int(PARENT.split("-")[2], 16))
        self.assertEqual(second.parent.span_id, first.context.span_id)
        children = [span for span in spans if span.parent.span_id == first.context.span_id
                    and span is not second]
        self.assertCountEqual([span.name for span in children], ["surpac."+name for name in PHASES])
        for child in children:
            self.assertEqual(dict(child.attributes), {"surpac.mode": "write", "surpac.duration_ns": 5,
                                                      "surpac.outcome": "completed"})
        export_text = "".join(span.to_json() for span in spans) + str(outgoing)
        for private in (SECRET_PATH, str(SECRET_COORD), str(SECRET_GRADE)):
            self.assertNotIn(private, export_text)


class TransportChaos(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = make_project(self)

    async def test_second_host_reconciles_original_operation_after_disconnect_once(self):
        publisher, _, _ = publication(self.root)
        submissions, checks = [], []
        receipt = self.root / "receipt.json"

        async def submit(payload):
            submissions.append(payload)
            self.assertTrue(publisher.publish(2, 1))
            atomic_write_json(receipt, dict(payload["params"], generation=2))
            raise ConnectionResetError("response dropped after publish")

        async def status(payload):
            checks.append(payload)
            durable = json.loads(receipt.read_bytes())
            self.assertEqual(durable["generation"], WorkspaceGenerationPublisher(publisher.root).current_generation)
            return dict(payload["params"], state="RETURNED_OK", commit_state=COMMITTED)

        client1 = AgentMCP(self.root, profile="core", backend={"surpac_scl_call": submit})
        backend2 = {"surpac_scl_call": submit, "surpac_function_get": status}
        client2 = AgentMCP(self.root, profile="core", backend=backend2)
        first = (await client1.call_tool("surpac_ir_run", ir_args("original"))).structuredContent
        self.assertEqual(first["state"], OUTCOME_UNKNOWN)
        query = dict(operation_id=first["operation_id"], action="reconcile")
        recovered = (await client2.call_tool("surpac_operation_status", query)).structuredContent
        self.assertEqual((recovered["state"], recovered["operation_id"]), (VERIFIED_PARTIAL, query["operation_id"]))
        again = (await client2.call_tool("surpac_operation_status", query)).structuredContent
        self.assertEqual(again["revision"], recovered["revision"])
        same_intent = (await client2.call_tool("surpac_ir_run", ir_args("original"))).structuredContent
        self.assertEqual(same_intent["operation_id"], first["operation_id"])
        self.assertEqual((len(submissions), len(checks), publisher.current_generation), (1, 1, 2))

    async def test_cancel_before_guest_send_and_after_send_have_distinct_effects(self):
        identity = {"worker_epoch": "synthetic-epoch", "worker_machine_id": "synthetic-machine"}
        sent, finish = asyncio.Event(), asyncio.Event()
        effects = []

        class Guest:
            async def call_tool(self, name, arguments):
                if name == "surpac_get_capabilities":
                    return CallToolResult(content=[], structuredContent={"execution_boundary": identity})
                effects.append(name)
                sent.set()
                await finish.wait()
                return CallToolResult(content=[])

        @asynccontextmanager
        async def session_factory(*_args):
            yield Guest()

        connection = IsolatedConnection(self.root, session_factory=session_factory)
        self.addAsyncCleanup(connection.close)
        with patch.object(connection, "_preflight", return_value=({}, identity)):
            active = asyncio.create_task(connection.call("active", {}))
            try:
                await asyncio.wait_for(sent.wait(), 3)
                queued = asyncio.create_task(connection.call("queued", {}))
                async with asyncio.timeout(3):
                    while connection.queue.empty():
                        await asyncio.sleep(0)
                for task, state in ((queued, NOT_SUBMITTED), (active, OUTCOME_UNKNOWN)):
                    task.cancel()
                    with self.assertRaises(IsolatedCallCancelled) as raised:
                        await task
                    self.assertEqual(raised.exception.state, state)
                self.assertEqual(effects, ["active"])
            finally:
                finish.set()
            await asyncio.wait_for(connection.queue.join(), 3)
            self.assertEqual(effects, ["active"])

    async def test_dirty_slot_is_destroyed_and_half_open_probe_recovers_without_trace_leaks(self):
        class Child:
            alive = True

            def wait_ready(self, _):
                return True

            def is_alive(self):
                return self.alive

            def destroy(self, _):
                self.alive = False

        pool = WarmPoolSupervisor(self.root, lambda _: Child(), licence_limit=1, gemcom_probe=lambda: True)
        self.addCleanup(pool.close)
        clock = [0]
        breaker = NativeCircuitBreaker(1, 5, clock=lambda: clock[0])
        budget = ErrorBudgetTracker(target_success=.5, window_sec=100, clock=lambda: clock[0])
        tracer, exporter = tracer_for(self)
        visited = []

        async def adapter(payload):
            with pool.acquire(mode="write") as lease:
                visited.append((lease.child, lease.workspace, lease.reused))
                if len(visited) == 1:
                    (lease.workspace / "dirty").write_bytes(b"partial")
                    raise OSError(f"{SECRET_PATH}: {SECRET_COORD}, {SECRET_GRADE}")
                self.assertEqual(breaker.state, CircuitState.HALF_OPEN)
                with self.assertRaises(NativeCircuitOpen), breaker.attempt():
                    self.fail("A second half-open probe was admitted")
                return dict(payload["params"], state="RETURNED_OK", commit_state=COMMITTED)

        agent = AgentMCP(self.root, profile="core", backend={"surpac_scl_call": adapter},
                         native_observability=NativeObservability(tracer=tracer, circuit_breaker=breaker,
                                                                  error_budget=budget))
        first = (await agent.call_tool("surpac_ir_run", ir_args("fault"))).structuredContent
        self.assertEqual(first["state"], OUTCOME_UNKNOWN)
        self.assertEqual(breaker.state, CircuitState.OPEN)
        self.assertFalse(visited[0][0].is_alive())
        self.assertFalse(visited[0][1].exists())
        stopped = (await agent.call_tool("surpac_ir_run", ir_args("gated"))).structuredContent
        self.assertEqual((stopped["state"], stopped["diagnostic"]["code"]),
                         (NOT_SUBMITTED, "SURPAC_E503_NATIVE_CIRCUIT_OPEN"))
        self.assertEqual(len(visited), 1)
        clock[0] = 5
        recovered = (await agent.call_tool("surpac_ir_run", ir_args("healthy"))).structuredContent
        self.assertIn(recovered["state"], (COMMITTED, VERIFIED_PARTIAL))
        self.assertEqual(breaker.state, CircuitState.CLOSED)
        self.assertIsNot(visited[1][0], visited[0][0])
        self.assertFalse(visited[1][2])
        self.assertEqual((budget.snapshot().requests, budget.snapshot().failures, budget.snapshot().exhausted),
                         (2, 1, False))
        spans = exporter.get_finished_spans()
        self.assertEqual(len(spans), 3*(len(PHASES)+1))
        error_spans = [span for span in spans if span.name == "surpac.native_call"
                       and span.attributes.get("surpac.outcome") == "error"]
        self.assertEqual(len(error_spans), 2)
        self.assertTrue(all(not span.events and span.status.description is None for span in error_spans))
        for secret in (SECRET_PATH, str(SECRET_COORD), str(SECRET_GRADE)):
            self.assertNotIn(secret, "".join(span.to_json() for span in spans))

    async def test_watchdog_deadline_and_error_budget_window(self):
        now = [0]
        watchdog = OperationWatchdog(5, clock=lambda: now[0])
        now[0] = 5
        with self.assertRaises(WatchdogExpired) as queued:
            await watchdog.run(lambda: self.fail("Expired work was invoked"), dispatch=True)
        self.assertEqual(queued.exception.state, NOT_SUBMITTED)
        with self.assertRaises(WatchdogExpired) as active:
            await OperationWatchdog(.05).run(asyncio.Event().wait, dispatch=True)
        self.assertEqual(active.exception.state, OUTCOME_UNKNOWN)
        budget = ErrorBudgetTracker(target_success=.9, window_sec=5, clock=lambda: now[0])
        budget.record(success=False)
        for _ in range(9):
            budget.record(success=True)
        self.assertEqual(budget.snapshot().allowed_failures, 1)
        self.assertFalse(budget.snapshot().exhausted)
        budget.record(success=False)
        self.assertTrue(budget.snapshot().exhausted)
        now[0] = 10
        self.assertEqual(budget.snapshot().requests, 0)

    async def test_watchdog_on_core_dispatch_keeps_original_id_and_forbids_replay(self):
        attempted = []

        async def slow_adapter(payload):
            attempted.append(payload["params"]["command_id"])
            await asyncio.Event().wait()

        agent = AgentMCP(self.root, profile="core", backend={"surpac_scl_call": slow_adapter},
                         native_observability=NativeObservability(timeout_sec=.05))
        first = (await agent.call_tool("surpac_ir_run", ir_args("slow"))).structuredContent
        retry = (await agent.call_tool("surpac_ir_run", ir_args("slow"))).structuredContent
        self.assertEqual((first["state"], retry["state"]), (OUTCOME_UNKNOWN, OUTCOME_UNKNOWN))
        self.assertEqual(first["operation_id"], retry["operation_id"])
        self.assertTrue(retry["reused"])
        self.assertEqual(attempted, ["slow"])


if __name__ == "__main__":
    unittest.main()
