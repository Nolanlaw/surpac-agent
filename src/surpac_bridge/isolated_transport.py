"""One persistent private guest channel; never retry an uncertain write."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
import json
from pathlib import Path, PureWindowsPath

from mcp import StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.shared.message import SessionMessage
from mcp.types import CallToolResult, JSONRPCMessage, JSONRPCRequest, JSONRPCResponse

from .isolated_executor import load_controller, provider_environment, snapshot, validate_ready
from .commit_boundary import NOT_SUBMITTED, OUTCOME_UNKNOWN


class ExecutionUnavailable(ValueError):
    def __init__(self, message: str, state=NOT_SUBMITTED):
        super().__init__(message)
        self.state = state


class IsolatedCallCancelled(asyncio.CancelledError):
    def __init__(self, state):
        super().__init__(state)
        self.state = state


@dataclass
class _QueuedCall:
    name: str
    arguments: dict
    future: asyncio.Future
    started: bool = False
    cancelled: bool = False


def _observe_failure(future):
    if not future.cancelled():
        future.exception()


def failure_detail(error: BaseException) -> str:
    if isinstance(error, BaseExceptionGroup):
        return "; ".join(dict.fromkeys(failure_detail(item) for item in error.exceptions))
    return str(error) or type(error).__name__


def application_control_failure(path: Path, offset: int) -> bool:
    """Inspect only this process's newly appended diagnostics, never old failures."""
    try:
        with path.open('rb') as stream:
            stream.seek(offset)
            recent = stream.read(65536).decode('utf8', errors='replace').casefold()
    except OSError:
        return False
    return any(marker in recent for marker in (
        'application control policy', '应用程序控制策略', '[winerror 4551]',
    ))


class GuestRPCClient:
    """Reuse SDK process/stdio handling; the guest does not import the SDK."""
    def __init__(self, read, write):
        self.read, self.write = read, write
        self.sequence = 0

    async def call_tool(self, name, arguments):
        self.sequence += 1
        request = JSONRPCRequest(jsonrpc="2.0", id=self.sequence, method="surpac/call",
            params=dict(name=name, arguments=arguments))
        async with asyncio.timeout(120):
            await self.write.send(SessionMessage(JSONRPCMessage(request)))
            received = await self.read.receive()
        if isinstance(received, Exception):
            raise received
        message = received.message.root
        if not isinstance(message, JSONRPCResponse) or message.id != self.sequence:
            raise ValueError("Unexpected guest reply; preserve IDs and explicitly reconnect during setup")
        return CallToolResult.model_validate(message.result)


@asynccontextmanager
async def guest_session(root: Path, config: dict):
    guest = PureWindowsPath(config["guest_root"])
    command = StdioServerParameters(command=str(config["provider_path"]),
        args=["target", "exec", "sandbox", "--cwd", str(guest), "--json", "--",
              str(guest / "runtime" / "python.exe"), "-X", "utf8", "-B", str(guest / "tools" / "native_guest_worker.py")],
        env=provider_environment(root), cwd=str(root))
    # Keep all stdio/AnyIO contexts in this one actor task, including their exits.
    log = root / "isolated" / "transport.stderr.log"
    with log.open("a", encoding="utf8") as errors:
        offset = log.stat().st_size
        try:
            async with stdio_client(command, errlog=errors) as (read, write):
                yield GuestRPCClient(read, write)
        except Exception as error:
            errors.flush()
            if application_control_failure(log, offset):
                raise ExecutionUnavailable(
                    "ISOLATED_APPLICATION_CONTROL_BLOCKED: Windows rejected a guest executable or native library. "
                    "Use a policy-compatible normal installation, then reconnect during explicit setup. "
                    "Host native tools remain available; security policy was not changed. "
                    "Diagnostic evidence: isolated/transport.stderr.log"
                ) from error
            raise


class IsolatedConnection:
    def __init__(self, root: Path, *, session_factory=guest_session, inspect=snapshot, max_queue_size=64):
        if type(max_queue_size) is not int or max_queue_size < 1:
            raise ValueError('The isolated queue must have a positive capacity')
        self.root = root
        self.session_factory = session_factory
        self.inspect = inspect
        self.state = "DISCONNECTED"
        self.error = None
        self.queue = asyncio.Queue(maxsize=max_queue_size)
        self.task = None
        self.ready = None
        self.identity = None
        self.start_lock = asyncio.Lock()
        self._closing = False

    async def _preflight(self):
        try:
            config = await asyncio.to_thread(load_controller, self.root)
            observed = await asyncio.to_thread(self.inspect, self.root, config)
            identity = validate_ready(config, observed)
        except Exception as error:
            raise ExecutionUnavailable(str(error)) from error
        if self.identity and identity != self.identity:
            raise ExecutionUnavailable("Worker generation changed; preserve previous run IDs and explicitly reconnect during setup", "OUTCOME_UNKNOWN")
        return config, identity

    async def _actor(self, config, identity):
        current = None
        try:
            async with self.session_factory(self.root, config) as client:
                hello = await client.call_tool("surpac_get_capabilities", {})
                boundary = (hello.structuredContent or {}).get("execution_boundary", {})
                if (hello.isError or boundary.get("worker_epoch") != identity["worker_epoch"]
                        or boundary.get("worker_machine_id") != identity["worker_machine_id"]):
                    raise ValueError("Connected executor did not prove the prepared isolated worker identity")
                self.identity, self.state = identity, "CONNECTED"
                self.ready.set_result(None)
                while True:
                    current = await self.queue.get()
                    try:
                        if current is None:
                            break
                        if current.cancelled:
                            continue
                        current.started = True
                        result = await client.call_tool(current.name, current.arguments)
                        current.future.set_result(result)
                    finally:
                        self.queue.task_done()
                    current = None
        except BaseException as error:
            self.state, self.error = "BROKEN", failure_detail(error)
            if not self.ready.done():
                self.ready.set_exception(ExecutionUnavailable(self.error))
            if current is not None and not current.future.done():
                current.future.set_exception(ExecutionUnavailable(self.error, OUTCOME_UNKNOWN))
        finally:
            while not self.queue.empty():
                queued = self.queue.get_nowait()
                self.queue.task_done()
                if queued is not None and not queued.future.done():
                    queued.future.set_exception(ExecutionUnavailable("Connection ended before this queued request was submitted"))
            if self.state != "BROKEN":
                self.state = "CLOSED"

    async def call(self, name: str, arguments: dict):
        queued = None
        try:
            async with self.start_lock:
                if self._closing or self.state in ("BROKEN", "CLOSED"):
                    raise ExecutionUnavailable("No automatic reconnect after connection loss: " + str(self.error))
                if self.queue.full():
                    raise ExecutionUnavailable('Isolated request queue is full')
                config, identity = await self._preflight()
                if self._closing:
                    raise ExecutionUnavailable('Isolated connection is closing')
                if self.task is None:
                    self.ready = asyncio.get_running_loop().create_future()
                    self.ready.add_done_callback(_observe_failure)
                    self.task = asyncio.create_task(self._actor(config, identity))
                await asyncio.shield(self.ready)
                if self._closing or self.state != 'CONNECTED':
                    raise ExecutionUnavailable('Isolated connection ended before this request was submitted')
                queued = _QueuedCall(name, arguments, asyncio.get_running_loop().create_future())
                try:
                    self.queue.put_nowait(queued)
                except asyncio.QueueFull as error:
                    raise ExecutionUnavailable('Isolated request queue is full') from error
            return await asyncio.shield(queued.future)
        except asyncio.CancelledError as error:
            if queued is not None and queued.started:
                queued.future.add_done_callback(_observe_failure)
                raise IsolatedCallCancelled(OUTCOME_UNKNOWN) from error
            if queued is not None:
                queued.cancelled = True
                queued.future.cancel()
            raise IsolatedCallCancelled(NOT_SUBMITTED) from error

    async def close(self):
        self._closing = True
        if self.task is None:
            return
        try:
            async with asyncio.timeout(5):
                await self.queue.put(None)
                await asyncio.shield(self.task)
        except TimeoutError:
            self.task.cancel()
            await self.task

