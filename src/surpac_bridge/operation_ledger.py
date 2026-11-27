"""Durable operation intents, dispatch receipts and protocol-independent reconciliation."""
from __future__ import annotations

import asyncio
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from html import escape
import json
from pathlib import Path
import re
from uuid import uuid4

from .commit_boundary import (
    CANCELLED_CONFIRMED, CANCEL_REQUESTED, COMMITTED, DISPATCHING, NOT_SUBMITTED,
    OUTCOME_UNKNOWN, PREPARED, QUARANTINED, VERIFIED_PARTIAL, atomic_write_json, interprocess_lock,
)
from .diagnostics import (
    AwaitingUserPrompt, EffectState, EnvelopeLevel, OperationRejected, UserInputRequired,
    make_diagnostic, utc_now,
)


AWAITING_USER = EffectState.AWAITING_USER.value
IN_FLIGHT = frozenset({DISPATCHING, OUTCOME_UNKNOWN, CANCEL_REQUESTED})
VERIFIED_STATES = frozenset({COMMITTED, VERIFIED_PARTIAL, QUARANTINED, CANCELLED_CONFIRMED})
EFFECTS = {
    PREPARED: EffectState.REJECTED_BEFORE_NATIVE, NOT_SUBMITTED: EffectState.REJECTED_BEFORE_NATIVE,
    AWAITING_USER: EffectState.AWAITING_USER, DISPATCHING: EffectState.OUTCOME_UNKNOWN,
    OUTCOME_UNKNOWN: EffectState.OUTCOME_UNKNOWN, CANCEL_REQUESTED: EffectState.OUTCOME_UNKNOWN,
    CANCELLED_CONFIRMED: EffectState.REJECTED_BEFORE_NATIVE, QUARANTINED: EffectState.OUTCOME_UNKNOWN,
    VERIFIED_PARTIAL: EffectState.VERIFIED_PARTIAL, COMMITTED: EffectState.COMMITTED,
}


def canonical_bytes(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def digest(value):
    return sha256(canonical_bytes(value)).hexdigest()


def _load(path):
    with path.open(encoding="utf-8") as stream:
        return json.load(stream)


@dataclass(frozen=True)
class DispatchResult:
    """An executor's explicit verification state and evidence."""
    state: str
    result: dict
    evidence_ref: str | None = None
    code: str = "SURPAC_OK"
    cause: str | None = None


class OperationLedger:
    def __init__(self, project_root):
        self.root = Path(project_root).resolve()
        self.directory = self.root / "runs" / "operations"
        self.index = self.directory / "_idempotency.json"

    def _path(self, operation_id):
        if not isinstance(operation_id, str) or not re.fullmatch(r"[a-f0-9]{32}", operation_id):
            raise OperationRejected("SURPAC_E404_OPERATION", "Use an operation ID returned by the ledger.")
        return self.directory / (operation_id + ".json")

    @contextmanager
    def _write(self):
        if not self.directory.parent.resolve().is_relative_to(self.root):
            raise OperationRejected("SURPAC_E422_ARTIFACT_PATH", "The operation directory must be owned by this project.")
        self.directory.mkdir(parents=True, exist_ok=True)
        if not self.directory.resolve().is_relative_to(self.root):
            raise OperationRejected("SURPAC_E422_ARTIFACT_PATH", "The operation directory must be owned by this project.")
        with interprocess_lock(self.directory / ".writer.lock"):
            yield

    def get(self, operation_id):
        try:
            return _load(self._path(operation_id))
        except FileNotFoundError:
            raise OperationRejected("SURPAC_E404_OPERATION", "Operation receipt not found.") from None

    def reserve(self, principal, op_id, args, idempotency_key, workspace_generation=0,
                envelope_level=EnvelopeLevel.L1_FULL_NATIVE, *, trace_context=None):
        for value in (principal, op_id, idempotency_key):
            if not isinstance(value, str) or not value.strip() or len(value) > 256:
                raise ValueError("Principal, operation and idempotency key must be nonempty strings up to 256 characters.")
        if type(workspace_generation) is not int or workspace_generation < 0 or not isinstance(args, dict):
            raise ValueError("Supply an argument object and a nonnegative workspace generation.")
        envelope_level = EnvelopeLevel(envelope_level)
        intent = dict(op_id=op_id, args=args, workspace_generation=workspace_generation,
                      envelope_level=envelope_level.value)
        intent_digest = digest(intent)
        index_key = digest([principal, idempotency_key])
        with self._write():
            entries = _load(self.index) if self.index.exists() else {}
            prior = entries.get(index_key)
            if prior is not None:
                if prior["intent_digest"] != intent_digest:
                    raise OperationRejected("SURPAC_E409_IDEMPOTENCY_CONFLICT",
                                            "This principal already used the key for a different intent.")
                path = self._path(prior["operation_id"])
                if path.exists():
                    return dict(_load(path), reused=True)
            else:
                prior = dict(operation_id=uuid4().hex, intent_digest=intent_digest, created_at=utc_now())
                # Reserve the ID first. A crash here can only leave an undispatched intent.
                entries[index_key] = prior
                atomic_write_json(self.index, entries)
                path = self._path(prior["operation_id"])
            record = dict(intent, **prior, principal=principal, revision=0, native_submitted=None,
                          trace_context=trace_context or {})
            record = self._store(record, PREPARED, code="SURPAC_I_PREPARED")
            return dict(record, reused=False)

    def _store(self, record, state, *, code, cause=None, evidence_ref=None, remediation_steps=None, **changes):
        operation_id = record["operation_id"]
        protection_overrides = {
            key: record[key] for key in ("active_protections", "degraded_protections") if key in record
        }
        envelope = make_diagnostic(
            code, cause or state, operation_id=operation_id, phase=state.lower(),
            effect_state=EFFECTS[state], envelope_level=record["envelope_level"],
            ok=state in (COMMITTED, VERIFIED_PARTIAL), evidence_ref=evidence_ref or
            f"surpac://operations/{operation_id}", severity="info" if code.startswith("SURPAC_I") else None,
            remediation_steps=(remediation_steps if remediation_steps is not None else
                               ["Reconcile the original operation ID."] if state in IN_FLIGHT else ()),
            **protection_overrides,
        )
        updated = dict(record, **envelope, state=state, updated_at=utc_now(),
                       revision=record["revision"] + 1)
        updated.update(changes)
        atomic_write_json(self._path(operation_id), updated)
        return updated

    def begin_dispatch(self, operation_id, *, expected_revision):
        with self._write():
            record = self.get(operation_id)
            if record["state"] != PREPARED or record["revision"] != expected_revision:
                return None
            return self._store(record, DISPATCHING, code="SURPAC_I_DISPATCHING",
                               native_submitted=None)

    def record_preflight(self, operation_id, issue, *, expected_revision):
        with self._write():
            record = self.get(operation_id)
            if record["state"] != PREPARED or record["revision"] != expected_revision:
                return record
            if isinstance(issue, UserInputRequired):
                prompt = AwaitingUserPrompt(
                    uuid4().hex, issue.cause, record["intent_digest"], issue.required_fields,
                    (datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat(), record["revision"] + 1,
                )
                return self._store(record, AWAITING_USER, code=issue.code, cause=issue.cause,
                                   evidence_ref=issue.evidence_ref, awaiting_user=asdict(prompt),
                                   remediation_steps=issue.remediation_steps, native_submitted=False)
            return self._store(record, NOT_SUBMITTED, code=issue.code, cause=issue.cause,
                               evidence_ref=issue.evidence_ref, remediation_steps=issue.remediation_steps,
                               native_submitted=False)

    def finish(self, operation_id, outcome, *, expected_revision=None):
        if not isinstance(outcome, DispatchResult) or outcome.state not in (
            *VERIFIED_STATES, OUTCOME_UNKNOWN, NOT_SUBMITTED
        ):
            raise ValueError("The executor must supply a supported dispatch outcome.")
        with self._write():
            record = self.get(operation_id)
            if record["state"] not in IN_FLIGHT or (
                expected_revision is not None and record["revision"] != expected_revision
            ):
                return record
            submitted = {
                COMMITTED: True, VERIFIED_PARTIAL: True, NOT_SUBMITTED: False,
                CANCELLED_CONFIRMED: record.get("native_submitted"),
                OUTCOME_UNKNOWN: None, QUARANTINED: None,
            }[outcome.state]
            return self._store(record, outcome.state, code=outcome.code, cause=outcome.cause,
                               result=outcome.result, evidence_ref=outcome.evidence_ref,
                               native_submitted=submitted)

    def submit(self, principal, op_id, args, idempotency_key, workspace_generation=0,
               envelope_level=EnvelopeLevel.L1_FULL_NATIVE, executor=None):
        record = self.reserve(principal, op_id, args, idempotency_key, workspace_generation, envelope_level)
        if record["reused"] or executor is None:
            return record
        operation_id = record["operation_id"]
        claimed = self.begin_dispatch(operation_id, expected_revision=record["revision"])
        if claimed is None:
            return dict(self.get(operation_id), reused=False)
        try:
            outcome = executor(claimed)
            if isinstance(outcome, dict):
                outcome = DispatchResult(COMMITTED, outcome)
            return dict(self.finish(operation_id, outcome), reused=False)
        except OperationRejected as issue:
            outcome = DispatchResult(NOT_SUBMITTED, {}, issue.evidence_ref, issue.code, issue.cause)
        except (Exception, asyncio.CancelledError):
            outcome = unknown_outcome()
        return dict(self.finish(operation_id, outcome), reused=False)

    def request_cancel(self, operation_id, reason=""):
        with self._write():
            record = self.get(operation_id)
            if record["state"] in (PREPARED, AWAITING_USER, NOT_SUBMITTED):
                return self._store(record, CANCELLED_CONFIRMED, code="SURPAC_I_CANCELLED",
                                   native_submitted=False, awaiting_user=None, cancel_reason=reason)
            if record["state"] in (DISPATCHING, OUTCOME_UNKNOWN):
                return self._store(record, CANCEL_REQUESTED, code="SURPAC_I_CANCEL_REQUESTED",
                                   cancel_reason=reason)
            return record

    def reconcile(self, operation_id, verifier=None):
        record = self.get(operation_id)
        if record["state"] not in IN_FLIGHT or verifier is None:
            return record
        outcome = verifier(record)
        if outcome is None:
            return self.get(operation_id)
        if not isinstance(outcome, DispatchResult) or outcome.state not in VERIFIED_STATES:
            raise ValueError("Reconciliation requires an independently observed verification state.")
        return self.finish(operation_id, outcome, expected_revision=record["revision"])

    def submit_user_input(self, operation_id, question_id, answers, expected_revision):
        with self._write():
            record = self.get(operation_id)
            prompt = record.get("awaiting_user") or {}
            if (record["state"] != AWAITING_USER or prompt.get("question_id") != question_id
                or type(expected_revision) is not int or prompt.get("resume_revision") != expected_revision
                or prompt.get("plan_digest") != record["intent_digest"]):
                raise OperationRejected("SURPAC_E412_INPUT_REVISION", "The question or resume revision is no longer current.")
            if datetime.fromisoformat(prompt["expires_at"]) <= datetime.now(timezone.utc):
                raise OperationRejected("SURPAC_E410_INPUT_EXPIRED", "The user question expired.")
            if (not isinstance(answers, dict) or set(answers) != set(prompt["required_fields"])
                or not all(isinstance(value, str) and value.strip() for value in answers.values())):
                raise OperationRejected("SURPAC_E422_INPUT_FIELDS", "Provide exactly the required nonempty text fields.")
            return self._store(record, PREPARED, code="SURPAC_I_INPUT_RECORDED", awaiting_user=None,
                               user_input=dict(record.get("user_input", {}), **answers))


def unknown_outcome():
    return DispatchResult(OUTCOME_UNKNOWN, {}, code="SURPAC_E202_OUTCOME_UNKNOWN",
                          cause="Dispatch began without a verified terminal receipt.")


def extract_trace_context(meta):
    """Return W3C trace headers from MCP metadata without attaching arbitrary metadata."""
    if not isinstance(meta, Mapping):
        return {}
    parent = meta.get("traceparent")
    if not isinstance(parent, str) or not re.fullmatch(
        r"[a-f0-9]{2}-[a-f0-9]{32}-[a-f0-9]{16}-[a-f0-9]{2}(?:-[a-f0-9-]+)?", parent
    ):
        return {}
    version, trace, span, _ = parent.split("-", 3)
    if version == "ff" or int(trace, 16) == 0 or int(span, 16) == 0 or (version == "00" and len(parent) != 55):
        return {}
    context = {"traceparent": parent}
    state = meta.get("tracestate")
    if (isinstance(state, str) and len(state) <= 512 and 1 <= len(state.split(",")) <= 32
        and all(re.fullmatch(r" *[a-z0-9][a-z0-9_*/@-]*=[ -+\--<>-~]+", member) for member in state.split(","))):
        context["tracestate"] = state
    return context


def to_sep2663_task(record):
    state = record["state"]
    task = dict(resultType="complete", taskId=record["operation_id"], createdAt=record["created_at"],
                lastUpdatedAt=record["updated_at"], ttlMs=None,
                statusMessage=record["diagnostic"]["cause"])
    if state == AWAITING_USER:
        prompt = AwaitingUserPrompt(**record["awaiting_user"])
        task.update(status="input_required", inputRequests={prompt.question_id: {
            "method": "elicitation/create", "params": prompt.elicitation(),
        }}, pollIntervalMs=1000)
    elif state == CANCELLED_CONFIRMED:
        task.update(status="cancelled")
    elif state in (COMMITTED, VERIFIED_PARTIAL, NOT_SUBMITTED, QUARANTINED):
        task.update(status="completed", result={
            "content": [{"type": "text", "text": task["statusMessage"]}],
            "structuredContent": {"operation": public_record(record)}, "isError": not record["ok"],
        })
    else:
        task.update(status="working", pollIntervalMs=1000)
    return task


def public_record(record):
    """Keep caller and raw input fields out of status resources and HTML."""
    return {key: value for key, value in record.items() if key not in {"principal", "args", "user_input"}}


def render_review_html(record):
    def escaped(value):
        return escape(str(value), quote=True)

    result = record.get("result") or {}
    missing = "".join(f"<li>{escaped(item)}</li>" for item in result.get("missing_evidence", []))
    artifacts = "".join(
        f"<li>{escaped(item['path'])} <code>{escaped(item['sha256'])}</code></li>"
        for item in result.get("artifacts", [])
        if isinstance(item, dict) and {"path", "sha256"} <= item.keys()
    )
    return (
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">'
        '<title>Surpac operation review</title><style>'
        'body{font:1rem system-ui;margin:2rem;overflow-wrap:anywhere}.missing{color:#a21625}</style>'
        f"<main><h1>Operation review</h1><p>{escaped(record['operation_id'])}</p>"
        f"<dl><dt>Intent SHA-256</dt><dd><code>{escaped(record['intent_digest'])}</code></dd>"
        f"<dt>Protection envelope</dt><dd>{escaped(record['envelope_level'])}</dd>"
        f"<dt>State</dt><dd>{escaped(record['state'])}</dd></dl>"
        f'<h2 class="missing">Missing evidence</h2><ul class="missing">{missing or "<li>None listed</li>"}</ul>'
        f"<h2>Artifact SHA-256</h2><ul>{artifacts or '<li>None recorded</li>'}</ul></main></html>"
    )
