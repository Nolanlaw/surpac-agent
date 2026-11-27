#!/usr/bin/env python3
"""Verify a sealed Surpac PQ protocol and two independent Ed25519 attestations.

The attestation contains protocol_sha256, sha256sums_sha256, task_results
(PQ-01 through PQ-05 mapped to objects with a boolean pass), and the
competent_person and independent_reviewer objects. Each signer supplies
license_id, key_id, signed_at and signature_b64. Both sign the bytes from
canonical_attestation_payload. The trusted-keys JSON is an operator-pinned
map of key_id to base64 raw Ed25519 public key.
"""

import argparse
from base64 import b64decode
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import re


CERTIFIED = "PQ_CERTIFIED_BY_HUMAN_CP"
NOT_CERTIFIED = "PQ_NOT_CERTIFIED"
_ROLES = ("competent_person", "independent_reviewer")
_TASKS = tuple(f"PQ-{number:02d}" for number in range(1, 6))
_PROTOCOL_FILES = ("protocol.json", "protocol.md")
_SUM_LINE = re.compile(rb"([a-fA-F0-9]{64}) [ *](protocol\.json|protocol\.md)")
_SHA256 = re.compile(r"[0-9a-f]{64}")


def canonical_attestation_payload(attestation):
    """Return sorted, compact UTF-8 JSON with only the two signatures removed."""
    payload = dict(attestation)
    for role in _ROLES:
        payload[role] = {key: value for key, value in attestation[role].items() if key != "signature_b64"}
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def _read_bytes(path, label, defects):
    try:
        data = Path(path).read_bytes()
    except OSError as issue:
        defects.append(f"{label} is missing or unreadable ({type(issue).__name__})")
        return None
    if not data.strip():
        defects.append(f"{label} is blank")
        return None
    return data


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _invalid_number(value):
    raise ValueError(f"Nonfinite JSON number {value}")


def _json_object(raw, label, defects):
    if raw is None:
        return {}
    try:
        value = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_object, parse_constant=_invalid_number)
        if isinstance(value, dict) and value:
            return value
    except (ValueError, RecursionError):
        pass
    defects.append(f"{label} must be a nonempty JSON object with unique keys")
    return {}


def _verify_bundle(bundle_dir, defects):
    bundle = Path(bundle_dir)
    files = {name: _read_bytes(bundle / name, name, defects) for name in (*_PROTOCOL_FILES, "SHA256SUMS")}
    _json_object(files["protocol.json"], "protocol.json", defects)
    if files["protocol.md"] is not None:
        try:
            if not files["protocol.md"].decode("utf-8-sig").strip():
                defects.append("protocol.md is blank")
        except UnicodeError:
            defects.append("protocol.md must be UTF-8")
    digests = {name: sha256(data).hexdigest() for name, data in files.items() if data is not None}
    expected = {}
    if files["SHA256SUMS"] is not None:
        for line in files["SHA256SUMS"].splitlines():
            match = _SUM_LINE.fullmatch(line)
            if match is None or match[2].decode("ascii") in expected:
                defects.append("SHA256SUMS contains a malformed, unexpected or duplicate entry")
                continue
            expected[match[2].decode("ascii")] = match[1].decode("ascii").lower()
        for name in _PROTOCOL_FILES:
            if name not in expected:
                defects.append(f"SHA256SUMS is missing {name}")
            elif name in digests and digests[name] != expected[name]:
                defects.append(f"{name} SHA-256 differs from SHA256SUMS")
    return digests


def _valid_identifier(value):
    return isinstance(value, str) and bool(value.strip()) and value == value.strip()


def _valid_signed_at(value):
    try:
        return isinstance(value, str) and "T" in value and datetime.fromisoformat(value).utcoffset() is not None
    except ValueError:
        return False


def _verify_signers(attestation, trusted_keys, defects):
    try:
        from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError:
        defects.append("Ed25519 verification runtime is unavailable")
        return

    signers = {}
    licenses, key_ids, public_keys = set(), set(), set()
    for role in _ROLES:
        signer = attestation.get(role)
        if not isinstance(signer, dict):
            defects.append(f"{role} is missing")
            continue
        signers[role] = signer
        license_id, key_id = signer.get("license_id"), signer.get("key_id")
        if not _valid_identifier(license_id):
            defects.append(f"{role} requires a license_id")
        elif license_id.casefold() in licenses:
            defects.append("The two roles must use distinct license IDs")
        else:
            licenses.add(license_id.casefold())
        if not _valid_identifier(key_id) or key_id not in trusted_keys:
            defects.append(f"{role} requires a trusted key_id")
        elif key_id in key_ids:
            defects.append("The two roles must use distinct key IDs")
        else:
            key_ids.add(key_id)
        if not _valid_signed_at(signer.get("signed_at")):
            defects.append(f"{role} requires an ISO-8601 signed_at with a timezone")

    if len(signers) != len(_ROLES):
        return
    try:
        payload = canonical_attestation_payload(attestation)
    except (ValueError, RecursionError):
        defects.append("The attestation cannot be encoded as canonical JSON")
        return
    for role, signer in signers.items():
        key_id = signer.get("key_id")
        if not _valid_identifier(key_id) or key_id not in trusted_keys:
            continue
        try:
            raw_key = b64decode(trusted_keys[key_id], validate=True)
            key = Ed25519PublicKey.from_public_bytes(raw_key)
            if raw_key in public_keys:
                defects.append("The two roles must use distinct Ed25519 public keys")
            public_keys.add(raw_key)
            signature = b64decode(signer.get("signature_b64"), validate=True)
            key.verify(signature, payload)
        except (InvalidSignature, UnsupportedAlgorithm, TypeError, ValueError):
            defects.append(f"{role} Ed25519 signature or trusted public key is invalid")


def verify_pq_submission(bundle_dir, attestation_path, trusted_keys_path):
    """Return a fail-closed verification report for the supplied evidence."""
    defects = []
    digests = _verify_bundle(bundle_dir, defects)
    attestation = _json_object(_read_bytes(attestation_path, "Attestation", defects), "Attestation", defects)
    trusted_keys = _json_object(_read_bytes(trusted_keys_path, "Trusted keys", defects), "Trusted keys", defects)
    if attestation:
        for field, name in (("protocol_sha256", "protocol.json"), ("sha256sums_sha256", "SHA256SUMS")):
            value = attestation.get(field)
            if not isinstance(value, str) or not _SHA256.fullmatch(value) or value != digests.get(name):
                defects.append(f"Attestation {field} does not bind the supplied {name}")
        tasks = attestation.get("task_results")
        for task_id in _TASKS:
            task = tasks.get(task_id) if isinstance(tasks, dict) else None
            if not isinstance(task, dict) or task.get("pass") is not True:
                defects.append(f"{task_id} requires pass=true")
        _verify_signers(attestation, trusted_keys, defects)
    return dict(status=NOT_CERTIFIED if defects else CERTIFIED, defects=defects, exit_code=int(bool(defects)))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--attestation", type=Path, required=True)
    parser.add_argument("--trusted-keys", type=Path, required=True)
    parser.add_argument("--json", action="store_true", help="Emit the verification report as JSON.")
    options = parser.parse_args(argv)
    report = verify_pq_submission(options.bundle, options.attestation, options.trusted_keys)
    if options.json:
        print(json.dumps(report, indent=2, allow_nan=False))
    else:
        print(report["status"])
        for defect in report["defects"]:
            print(f"- {defect}")
    return report["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
