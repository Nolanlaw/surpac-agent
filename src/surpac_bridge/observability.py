"""Local opt-in tracing and bounded native dispatch controls."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Mapping
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from enum import StrEnum
from fractions import Fraction
import math
from threading import Lock
import time

from .commit_boundary import NOT_SUBMITTED, OUTCOME_UNKNOWN
from .diagnostics import OperationRejected


PHASES = ("queue", "identity_check", "native_call", "receipt_persist", "independent_verify", "publish")
_TRACE_STATE = "surpac=phase4"
_MODES = ("read", "write", "reconcile")


class PhaseSpanRecorder:
    """Emit six child spans with measured durations or an explicit skipped outcome."""

    def __init__(self, tracer, headers=None, *, clock_ns=time.monotonic_ns):
        self._tracer = tracer
        self._headers = headers
        self._clock = clock_ns
        self._seen = set()
        self._root = None
        self._context = None
        self._failed = False

    def __enter__(self):
        # Lazy imports keep the default, uninstrumented runtime independent of OTel.
        from opentelemetry.context import Context
        from opentelemetry.trace import set_span_in_context
        from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

        if self._root is not None:
            raise RuntimeError("Use a fresh recorder for each operation")
        self._propagator = TraceContextTextMapPropagator()
        carrier = {}
        if isinstance(self._headers, Mapping):
            parent = self._headers.get("traceparent")
            if type(parent) is str and len(parent) <= 512:
                carrier = {"traceparent": parent, "tracestate": _TRACE_STATE}
        # Ambient baggage and arbitrary vendor state could contain project data.
        parent_context = self._propagator.extract(carrier, context=Context())
        self._root = self._tracer.start_span("surpac.operation", context=parent_context)
        self._context = set_span_in_context(self._root, Context())
        return self

    def headers(self):
        """Propagate the operation parent and the fixed Surpac vendor entry."""
        if self._context is None:
            raise RuntimeError("Enter the recorder before propagating a span")
        carrier = {}
        self._propagator.inject(carrier, context=self._context)
        if "traceparent" in carrier:
            carrier["tracestate"] = _TRACE_STATE
        return carrier

    @contextmanager
    def phase(self, name, attributes=None):
        from opentelemetry.trace import Status, StatusCode

        if name not in PHASES or name in self._seen or self._context is None:
            raise ValueError("Each known lifecycle phase can be recorded once per operation")
        self._seen.add(name)
        mode = attributes.get("mode") if isinstance(attributes, Mapping) else None
        safe = {"surpac.mode": mode} if type(mode) is str and mode in _MODES else {}
        start = self._clock()
        span = self._tracer.start_span(f"surpac.{name}", context=self._context, attributes=safe)
        outcome = "completed"
        try:
            yield
        except BaseException:
            self._failed = True
            outcome = "error"
            # Avoid default exception events, messages and stack traces.
            span.set_status(Status(StatusCode.ERROR))
            raise
        finally:
            span.set_attribute("surpac.outcome", outcome)
            span.set_attribute("surpac.duration_ns", max(0, self._clock() - start))
            span.end()

    def __exit__(self, exc_type, exc, traceback):
        from opentelemetry.trace import Status, StatusCode

        try:
            for name in PHASES:
                if name not in self._seen:
                    span = self._tracer.start_span(f"surpac.{name}", context=self._context,
                                                   attributes={"surpac.outcome": "skipped"})
                    span.end()
            if exc_type is not None or self._failed:
                self._root.set_status(Status(StatusCode.ERROR))
        finally:
            self._context = None
            self._root.end()


class CircuitState(StrEnum):
    CLOSED = "CLOSED"
    OPEN = "OPEN"
    HALF_OPEN = "HALF_OPEN"


class NativeCircuitOpen(OperationRejected):
    """A call was rejected before entering the native adapter."""

    def __init__(self):
        super().__init__("SURPAC_E503_NATIVE_CIRCUIT_OPEN",
                         "Native dispatch is temporarily unavailable during transport recovery.")


class NativeCircuitBreaker:
    """Consecutive failures open the circuit. Permit one probe after cooldown."""

    def __init__(self, failure_threshold=3, recovery_timeout_sec=30, *, clock=time.monotonic):
        if (type(failure_threshold) is not int or failure_threshold < 1
                or not math.isfinite(recovery_timeout_sec) or recovery_timeout_sec <= 0):
            raise ValueError("Supply a positive failure threshold and cooldown")
        self._threshold, self._cooldown, self._clock = failure_threshold, recovery_timeout_sec, clock
        self._lock = Lock()
        self._state = CircuitState.CLOSED
        self._epoch = self._failures = 0
        self._retry_at = 0

    @property
    def state(self):
        with self._lock:
            return self._state

    @contextmanager
    def attempt(self):
        with self._lock:
            if self._state == CircuitState.HALF_OPEN or (
                self._state == CircuitState.OPEN and self._clock() < self._retry_at
            ):
                raise NativeCircuitOpen()
            if self._state == CircuitState.OPEN:
                self._state = CircuitState.HALF_OPEN
            epoch = self._epoch
        succeeded = False
        try:
            yield
            succeeded = True
        finally:
            self._complete(epoch, succeeded)

    def _complete(self, epoch, succeeded):
        with self._lock:
            if epoch != self._epoch:
                return
            if succeeded:
                self._failures = 0
                if self._state == CircuitState.HALF_OPEN:
                    self._state = CircuitState.CLOSED
                    self._epoch += 1
                return
            self._failures += 1
            if self._state == CircuitState.HALF_OPEN or self._failures >= self._threshold:
                self._state = CircuitState.OPEN
                self._retry_at = self._clock() + self._cooldown
                self._epoch += 1


class WatchdogExpired(TimeoutError):
    def __init__(self, state):
        self.state = state
        super().__init__(f"Operation deadline expired ({state})")


class OperationWatchdog:
    """One end-to-end deadline. Expiry after dispatch requires reconciliation."""

    def __init__(self, timeout_sec, *, clock=time.monotonic):
        if not math.isfinite(timeout_sec) or timeout_sec <= 0:
            raise ValueError("Supply a positive operation deadline")
        self._clock = clock
        self._deadline = clock() + timeout_sec
        self._dispatched = False

    def _expired(self):
        return WatchdogExpired(OUTCOME_UNKNOWN if self._dispatched else NOT_SUBMITTED)

    def check(self):
        remaining = self._deadline - self._clock()
        if remaining <= 0:
            raise self._expired()
        return remaining

    def mark_dispatched(self):
        self.check()
        self._dispatched = True

    async def run(self, work, *, dispatch=False):
        timer = asyncio.timeout(self.check())
        try:
            async with timer:
                if dispatch:
                    self.mark_dispatched()
                outcome = await work()
        except (asyncio.CancelledError, TimeoutError):
            if timer.expired():
                raise self._expired() from None
            raise
        if timer.expired():
            raise self._expired()
        self.check()
        return outcome


@dataclass(frozen=True)
class ErrorBudget:
    requests: int
    failures: int
    allowed_failures: int

    @property
    def exhausted(self):
        return self.failures > self.allowed_failures


class ErrorBudgetTracker:
    """Summarize a rolling window of completed native transport attempts."""

    def __init__(self, target_success=0.99, window_sec=3600, *, clock=time.monotonic):
        if (not math.isfinite(target_success) or not 0 <= target_success <= 1
                or not math.isfinite(window_sec) or window_sec <= 0):
            raise ValueError("Supply a success target in [0, 1] and a positive window")
        self._allowed_rate = 1 - Fraction(str(target_success))
        self._window, self._clock = window_sec, clock
        self._events = deque()
        self._failures = 0
        self._lock = Lock()

    def _expire(self, now):
        while self._events and self._events[0][0] <= now - self._window:
            _, failed = self._events.popleft()
            self._failures -= failed

    def record(self, *, success):
        if type(success) is not bool:
            raise TypeError("Record an observed success or failure")
        with self._lock:
            now = self._clock()
            self._expire(now)
            self._events.append((now, not success))
            self._failures += not success

    def snapshot(self):
        with self._lock:
            self._expire(self._clock())
            requests = len(self._events)
            return ErrorBudget(requests, self._failures, math.floor(requests * self._allowed_rate))


@dataclass(frozen=True)
class NativeObservability:
    """Deployment settings for core dispatch. The caller owns the tracer provider."""

    tracer: object | None = None
    circuit_breaker: NativeCircuitBreaker | None = None
    timeout_sec: float | None = None
    error_budget: ErrorBudgetTracker | None = None

    def __post_init__(self):
        if self.timeout_sec is not None and (not math.isfinite(self.timeout_sec) or self.timeout_sec <= 0):
            raise ValueError("Supply a positive native dispatch timeout")

    @contextmanager
    def phases(self, headers):
        if self.tracer is None:
            yield nullcontext
        else:
            with PhaseSpanRecorder(self.tracer, headers) as recorder:
                yield recorder.phase

    async def dispatch(self, work):
        gate = self.circuit_breaker.attempt() if self.circuit_breaker else nullcontext()
        budget = self.error_budget
        rejection = None
        with gate:
            try:
                result = await work() if self.timeout_sec is None else await OperationWatchdog(
                    self.timeout_sec).run(work, dispatch=True)
            except OperationRejected as issue:
                # A structured domain rejection is an available transport.
                rejection = issue
            except WatchdogExpired as issue:
                if issue.state == NOT_SUBMITTED:
                    raise OperationRejected("SURPAC_E408_NATIVE_DEADLINE",
                                            "The deadline expired before entering the native adapter.") from issue
                if budget:
                    budget.record(success=False)
                raise
            except (Exception, asyncio.CancelledError):
                if budget:
                    budget.record(success=False)
                raise
            if budget:
                budget.record(success=True)
        if rejection is not None:
            raise rejection
        return result
