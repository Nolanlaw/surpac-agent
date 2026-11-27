"""Structured outcomes shared by core tools, the ledger and UI services."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
from typing import TypedDict


class EffectState(StrEnum):
    REJECTED_BEFORE_NATIVE = "REJECTED_BEFORE_NATIVE"
    AWAITING_USER = "AWAITING_USER"
    OUTCOME_UNKNOWN = "OUTCOME_UNKNOWN"
    VERIFIED_PARTIAL = "VERIFIED_PARTIAL"
    COMMITTED = "COMMITTED"


class EnvelopeLevel(StrEnum):
    L1_FULL_NATIVE = "L1_FULL_NATIVE"
    L2_COMPILED_IR = "L2_COMPILED_IR"
    L3_SUPERVISED_UI = "L3_SUPERVISED_UI"
    L4_ISOLATED_MANUAL = "L4_ISOLATED_MANUAL"


PROTECTIONS = {
    EnvelopeLevel.L1_FULL_NATIVE: ("owned_workspace", "bound_intent", "native_receipts"),
    EnvelopeLevel.L2_COMPILED_IR: ("owned_workspace", "bound_intent", "restricted_compiler"),
    EnvelopeLevel.L3_SUPERVISED_UI: ("owned_workspace", "observed_control", "single_use_revision"),
    EnvelopeLevel.L4_ISOLATED_MANUAL: ("isolated_workspace", "manual_supervision"),
}


class Diagnostic(TypedDict):
    code: str
    severity: str
    cause: str
    safe_to_retry: bool
    evidence_ref: str | None
    remediation_steps: list[str]


class AgentDiagnostic(TypedDict):
    ok: bool
    operation_id: str | None
    phase: str
    effect_state: str
    envelope_level: str
    active_protections: list[str]
    degraded_protections: list[str]
    diagnostic: Diagnostic


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def make_diagnostic(
    code: str, cause: str, *, operation_id: str | None = None, phase: str = "preflight",
    effect_state: EffectState = EffectState.REJECTED_BEFORE_NATIVE,
    envelope_level: EnvelopeLevel = EnvelopeLevel.L1_FULL_NATIVE, ok: bool = False,
    severity: str | None = None, safe_to_retry: bool = False, evidence_ref: str | None = None,
    remediation_steps=(), active_protections=None, degraded_protections=(),
) -> AgentDiagnostic:
    return AgentDiagnostic(
        ok=ok, operation_id=operation_id, phase=phase, effect_state=EffectState(effect_state).value,
        envelope_level=EnvelopeLevel(envelope_level).value,
        active_protections=list(PROTECTIONS[envelope_level] if active_protections is None else active_protections),
        degraded_protections=list(degraded_protections),
        diagnostic=Diagnostic(code=code, severity=severity or ("info" if ok else "error"),
                              cause=cause, safe_to_retry=safe_to_retry, evidence_ref=evidence_ref,
                              remediation_steps=list(remediation_steps)),
    )


@dataclass(frozen=True)
class AwaitingUserPrompt:
    question_id: str
    prompt: str
    plan_digest: str
    required_fields: tuple[str, ...]
    expires_at: str
    resume_revision: int

    def elicitation(self) -> dict:
        """Use the same field names and revision binding with MRTR or form elicitation."""
        return {
            "mode": "form", "message": self.prompt,
            "requestedSchema": {
                "type": "object",
                "properties": {field: {"type": "string"} for field in self.required_fields},
                "required": list(self.required_fields),
                "additionalProperties": False,
            },
        }


class OperationRejected(ValueError):
    """A positively identified rejection before effects, or an invalid request."""
    def __init__(self, code: str, cause: str, *, evidence_ref=None, remediation_steps=()):
        super().__init__(f"{code}: {cause}")
        self.code = code
        self.cause = cause
        self.evidence_ref = evidence_ref
        self.remediation_steps = remediation_steps


class UserInputRequired(OperationRejected):
    def __init__(self, code: str, prompt: str, required_fields, *, evidence_ref=None):
        super().__init__(code, prompt, evidence_ref=evidence_ref)
        self.required_fields = tuple(required_fields)
