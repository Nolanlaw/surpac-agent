"""Read-only signature and survey provenance verification for approved packages."""

from base64 import b64decode
from datetime import datetime
import json
import re

from .phase3_inputs import identifier, index_rows, positive, vector
from .spatial_contracts import content_fingerprint


def _is_digest(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def _signature_valid(payload, signature, trusted_public_keys):
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    key_id = signature["key_id"]
    if key_id not in trusted_public_keys:
        return False
    try:
        encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        key = Ed25519PublicKey.from_public_bytes(b64decode(trusted_public_keys[key_id], validate=True))
        key.verify(b64decode(signature["signature_b64"], validate=True), encoded.encode("utf-8"))
    except (ValueError, InvalidSignature):
        return False
    return True


def _source_ok(row):
    return isinstance(row.get("source_ref"), str) and bool(row["source_ref"].strip()) and _is_digest(row.get("source_sha256"))


def audit_approved_blast_package(package, trusted_public_keys, *, displacement_tolerance_m=0.01):
    """Verify detached approval evidence, exact source IDs and survey provenance.

    trusted_public_keys maps pinned signer IDs to base64 raw Ed25519 public keys.
    Survey and source digests are checked for completeness within the signed
    record. License status and source files remain evidence supplied by the caller.
    """
    tolerance = positive(displacement_tolerance_m, "displacement tolerance")
    payload, signature = package["payload"], package["signature"]
    package_id = identifier(payload["package_id"], "package_id")
    payload_hash = content_fingerprint(payload)
    signature_valid = _signature_valid(payload, signature, trusted_public_keys)
    engineer = payload.get("engineer", {})
    engineer_fields = ("name", "license_id", "licensing_authority", "signed_at")
    signed_at = engineer.get("signed_at")
    try:
        dated = isinstance(signed_at, str) and datetime.fromisoformat(signed_at).utcoffset() is not None
    except ValueError:
        dated = False
    attestation = dated and all(isinstance(engineer.get(key), str) and engineer[key].strip() for key in engineer_fields)
    holes = index_rows(payload.get("source_holes", []), "hole_id")
    monitors = index_rows(payload.get("bmm", []), "monitor_id")
    deviations = index_rows(payload.get("survey_deviations", []), "hole_id")
    defects = []
    if payload.get("approval_status") != "APPROVED":
        defects.append(dict(check="approval_status"))
    if not signature_valid:
        defects.append(dict(check="trusted_payload_signature"))
    if not attestation:
        defects.append(dict(check="engineer_attestation"))
    if not holes:
        defects.append(dict(check="source_hole_inventory"))
    for key, row in holes.items():
        if not _source_ok(row):
            defects.append(dict(check="source_hole_provenance", hole_id=key))
        if key not in deviations:
            defects.append(dict(check="missing_survey_deviation", hole_id=key))
    for key, row in deviations.items():
        if key not in holes or not isinstance(row.get("survey_id"), str) or not row["survey_id"].strip() or not _source_ok(row):
            defects.append(dict(check="survey_deviation_provenance", hole_id=key))
        try:
            vector(row.get("deviation_m", []), "survey deviation")
        except (TypeError, ValueError):
            defects.append(dict(check="survey_deviation_vector", hole_id=key))
    if not monitors:
        defects.append(dict(check="bmm_inventory"))
    for key, row in monitors.items():
        before_id, after_id = row.get("before_survey_id"), row.get("after_survey_id")
        if not (_source_ok(row) and isinstance(before_id, str) and before_id.strip()
                and isinstance(after_id, str) and after_id.strip() and before_id != after_id):
            defects.append(dict(check="bmm_survey_provenance", monitor_id=key))
        try:
            before = vector(row.get("before_xyz", []), "pre-survey coordinate")
            after = vector(row.get("after_xyz", []), "post-survey coordinate")
            displacement = vector(row.get("displacement_m", []), "BMM displacement")
            error = sum((b-a-d)**2 for a, b, d in zip(before, after, displacement))**0.5
        except (TypeError, ValueError):
            defects.append(dict(check="bmm_displacement_vector", monitor_id=key))
        else:
            if error > tolerance:
                defects.append(dict(check="bmm_displacement_residual", monitor_id=key, residual_m=error))
    return dict(package_id=package_id, payload_sha256=payload_hash, signature_valid=signature_valid,
                signer_key_id=signature["key_id"], engineer_attestation_complete=bool(attestation),
                source_hole_count=len(holes), bmm_record_count=len(monitors), survey_deviation_count=len(deviations),
                displacement_tolerance_m=tolerance, evidence_complete=not defects, defects=defects)
