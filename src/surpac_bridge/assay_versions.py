"""Assay observation versioning, normalization, planning, and immutable updates.

Provides pure functions for immutable append-only assay observations, separation of
analysis roles, explicit preference resolution, duplicate QAQC isolation,
support and analyte compatibility checks, interval overlap validation, exact decimal
unit conversions, canonical plan digests, and atomic, tamper-resistant application.

All created test fixtures and examples are explicitly SYNTHETIC_TEST_FIXTURE,
not actual Macpass data or certified geology.
"""
from __future__ import annotations

import copy
from decimal import Decimal, InvalidOperation
import hashlib
import json
import math
import re
from typing import Any, Mapping, Sequence

VALID_ROLES = frozenset({
    "primary",
    "reassay",
    "field_duplicate",
    "pulp_duplicate",
    "crm",
    "blank",
})

UNIT_FACTORS = {
    "pct": Decimal("10000"),
    "%": Decimal("10000"),
    "percent": Decimal("10000"),
    "ppm": Decimal("1"),
    "mg/kg": Decimal("1"),
    "g/t": Decimal("1"),
    "ppb": Decimal("0.001"),
}

CANONICAL_UNITS = {
    "pct": "pct",
    "%": "pct",
    "percent": "pct",
    "ppm": "ppm",
    "mg/kg": "mg/kg",
    "g/t": "g/t",
    "ppb": "ppb",
}


def normalize_unit(unit: str) -> str:
    """Validate and return canonical unit string."""
    clean = unit.strip().lower()
    if clean not in CANONICAL_UNITS:
        raise ValueError(f"Unsupported or ambiguous unit: {unit!r}")
    return CANONICAL_UNITS[clean]


def convert_unit(value: Decimal, from_unit: str, to_unit: str) -> Decimal:
    """Convert value between compatible concentration/mass-fraction units using Decimal arithmetic.

    Does not infer units by magnitude.
    """
    if not isinstance(value, Decimal):
        value = Decimal(str(value))

    u_from = normalize_unit(from_unit)
    u_to = normalize_unit(to_unit)

    if u_from == u_to:
        return value

    factor_from = UNIT_FACTORS[u_from]
    factor_to = UNIT_FACTORS[u_to]

    val_in_ppm = value * factor_from
    return val_in_ppm / factor_to


def _parse_decimal(val: Any, field_name: str) -> Decimal:
    if isinstance(val, Decimal):
        dec = val
    elif isinstance(val, (int, float)):
        if isinstance(val, float) and (math.isnan(val) or math.isinf(val)):
            raise ValueError(f"Non-finite value in {field_name}: {val}")
        dec = Decimal(str(val))
    elif isinstance(val, str):
        val_str = val.strip()
        if val_str.lower() in ("nan", "inf", "-inf"):
            raise ValueError(f"Non-finite value in {field_name}: {val}")
        try:
            dec = Decimal(val_str)
        except InvalidOperation as err:
            raise ValueError(f"Invalid decimal for {field_name}: {val!r}") from err
    else:
        raise ValueError(f"Unsupported type for {field_name}: {type(val)}")

    if not dec.is_finite():
        raise ValueError(f"Non-finite value in {field_name}: {val}")
    return dec


def serialize_for_digest(obj: Any) -> Any:
    """Recursively convert Decimal, Path, and sets to deterministic JSON serializable types."""
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, (int, float, str, bool)) or obj is None:
        return obj
    if isinstance(obj, (set, frozenset)):
        return sorted([serialize_for_digest(item) for item in obj])
    if isinstance(obj, (list, tuple)):
        return [serialize_for_digest(item) for item in obj]
    if isinstance(obj, (dict, Mapping)):
        return {str(k): serialize_for_digest(v) for k, v in sorted(obj.items())}
    return str(obj)


def digest(value: Any) -> str:
    """Canonical SHA-256 digest of arbitrary structured dictionary or list."""
    clean = serialize_for_digest(value)
    serialized = json.dumps(
        clean,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def normalize_observations(
    rows: Sequence[Mapping[str, Any]],
    mapping: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Normalize raw observation rows according to explicit schema.

    Preserves raw inputs and original numeric text. Absent true sampleID cannot
    be fabricated from a hole interval.
    """
    normalized: list[dict[str, Any]] = []

    for idx, raw_row in enumerate(rows):
        if mapping:
            row: dict[str, Any] = {}
            for k, v in raw_row.items():
                mapped_k = mapping.get(k, k)
                if mapped_k in row:
                    raise ValueError(f"Row {idx}: mapping collision for {mapped_k}")
                row[mapped_k] = v
        else:
            row = dict(raw_row)

        obs_id = str(row.get("observation_id") or "").strip()
        if not obs_id:
            raise ValueError(f"Row {idx}: missing required observation_id")

        raw_sample_id = row.get("sample_id")
        sample_id: str | None = None
        if raw_sample_id is not None:
            s_val = str(raw_sample_id).strip()
            if s_val and s_val.upper() not in ("", "NONE", "NULL", "NA", "N/A"):
                sample_id = s_val

        hole_id = str(row.get("hole_id") or "").strip()
        if not hole_id and str(row.get("analysis_role", "")).lower() in ("primary", "reassay", "field_duplicate", "pulp_duplicate"):
            raise ValueError(f"Row {idx} ({obs_id}): missing hole_id")

        if "from_m" not in row or "to_m" not in row:
            raise ValueError(f"Row {idx} ({obs_id}): missing from_m or to_m")
        from_m = _parse_decimal(row["from_m"], "from_m")
        to_m = _parse_decimal(row["to_m"], "to_m")

        if from_m < Decimal("0") or to_m < Decimal("0"):
            raise ValueError(f"Row {idx} ({obs_id}): depths must be nonnegative (from_m={from_m}, to_m={to_m})")
        if from_m >= to_m:
            raise ValueError(f"Row {idx} ({obs_id}): from_m ({from_m}) must be strictly less than to_m ({to_m})")

        raw_analyte = str(row.get("analyte") or "").strip()
        if not raw_analyte:
            raise ValueError(f"Row {idx} ({obs_id}): missing analyte")
        analyte = raw_analyte.lower()

        raw_unit = str(row.get("unit") or "").strip()
        if not raw_unit:
            raise ValueError(f"Row {idx} ({obs_id}): missing unit")
        unit = normalize_unit(raw_unit)

        raw_role = str(row.get("analysis_role", "")).strip().lower()
        if raw_role not in VALID_ROLES:
            raise ValueError(f"Row {idx} ({obs_id}): invalid analysis_role: {raw_role!r}")
        analysis_role = raw_role

        raw_parent = row.get("parent_observation_id")
        parent_obs_id: str | None = None
        if raw_parent is not None:
            p_val = str(raw_parent).strip()
            if p_val and p_val.upper() not in ("", "NONE", "NULL", "NA", "N/A"):
                parent_obs_id = p_val

        raw_val = row.get("value_text")
        if raw_val is None:
            val_text = ""
        else:
            val_text = str(raw_val).strip()

        value_status: str
        value_numeric: Decimal | None
        detection_limit: Decimal | None = None

        if val_text.upper() in ("", "NA", "N/A", "NULL", "NONE"):
            value_status = "missing"
            value_numeric = None
        elif val_text.startswith("<"):
            limit_str = val_text[1:].strip()
            detection_limit = _parse_decimal(limit_str, "detection_limit")
            if detection_limit <= Decimal("0"):
                raise ValueError(f"Row {idx} ({obs_id}): invalid detection limit {limit_str}")
            value_status = "censored"
            value_numeric = None
        elif val_text.startswith(">"):
            limit_str = val_text[1:].strip()
            detection_limit = _parse_decimal(limit_str, "upper_detection_limit")
            value_status = "censored"
            value_numeric = None
        else:
            value_numeric = _parse_decimal(val_text, "value_text")
            if value_numeric < Decimal("0"):
                raise ValueError(f"Row {idx} ({obs_id}): negative assay value {val_text}")
            value_status = "numeric"

        source_file = str(row["source_file"]) if row.get("source_file") is not None else None
        source_row = int(row["source_row"]) if row.get("source_row") is not None else None
        cert_id = str(row["certificate_id"]).strip() if row.get("certificate_id") else None
        lab_id = str(row["lab_id"]).strip() if row.get("lab_id") else None
        batch_id = str(row["batch_id"]).strip() if row.get("batch_id") else None

        normalized.append({
            "observation_id": obs_id,
            "sample_id": sample_id,
            "hole_id": hole_id,
            "from_m": from_m,
            "to_m": to_m,
            "analyte": analyte,
            "value_text": val_text,
            "value_status": value_status,
            "value_numeric": value_numeric,
            "detection_limit": detection_limit,
            "unit": unit,
            "unit_raw": str(row.get("unit_raw", raw_unit)),
            "analysis_role": analysis_role,
            "parent_observation_id": parent_obs_id,
            "certificate_id": cert_id,
            "lab_id": lab_id,
            "batch_id": batch_id,
            "source_file": source_file,
            "source_row": source_row,
        })

    return normalized


def _extract_observations(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, Mapping) and "observations" in data:
        return list(data["observations"])
    if isinstance(data, Sequence):
        return list(data)
    raise ValueError(f"Expected sequence or dict with 'observations', got {type(data)}")


def _extract_preferences(data: Any) -> list[dict[str, Any]]:
    if data is None:
        return []
    if isinstance(data, Mapping) and "preferences" in data:
        return list(data["preferences"])
    if isinstance(data, Sequence):
        return list(data)
    raise ValueError(f"Expected sequence or dict with 'preferences', got {type(data)}")


def _observation_canonical_tuple(obs: Mapping[str, Any]) -> tuple:
    return (
        obs.get("observation_id"),
        obs.get("sample_id"),
        obs.get("hole_id"),
        str(obs.get("from_m")),
        str(obs.get("to_m")),
        str(obs.get("analyte")),
        str(obs.get("value_text")),
        str(obs.get("unit")),
        obs.get("unit_raw"),
        str(obs.get("analysis_role")),
        obs.get("parent_observation_id"),
        obs.get("certificate_id"),
        obs.get("lab_id"),
        obs.get("batch_id"),
        obs.get("source_file"),
        obs.get("source_row"),
    )


def plan_update(
    baseline: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    incoming: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    preferences: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Plan an immutable assay update with validation, conflict resolution, and canonical hash.

    Does not mutate caller inputs.
    """
    # Defensive deepcopy of raw lists to guarantee zero mutation of caller inputs
    baseline_list = copy.deepcopy(_extract_observations(baseline))
    incoming_list = copy.deepcopy(_extract_observations(incoming))
    prefs_list = copy.deepcopy(_extract_preferences(preferences))

    # Calculate input hashes before any internal normalization
    baseline_sha256 = digest(baseline_list)
    incoming_sha256 = digest(incoming_list)
    preferences_sha256 = digest(prefs_list)

    # Re-derive all numeric and support fields; a caller-supplied status is not
    # evidence of validation.
    norm_incoming = normalize_observations(incoming_list)
    norm_baseline = normalize_observations(baseline_list)

    errors: list[str] = []
    warnings: list[str] = []
    missing_qc_notes: list[str] = []

    # Map existing observations by ID
    baseline_by_id: dict[str, dict[str, Any]] = {
        obs["observation_id"]: obs for obs in norm_baseline
    }
    if len(baseline_by_id) != len(norm_baseline):
        errors.append("Duplicate immutable observation IDs in baseline")

    idempotent_replays: list[str] = []
    additions: list[str] = []
    new_obs_by_id: dict[str, dict[str, Any]] = {}

    for obs in norm_incoming:
        obs_id = obs["observation_id"]
        if obs_id in baseline_by_id:
            existing = baseline_by_id[obs_id]
            # Check canonical equality
            if _observation_canonical_tuple(existing) == _observation_canonical_tuple(obs):
                idempotent_replays.append(obs_id)
            else:
                errors.append(
                    f"Same ID different content for observation {obs_id}: "
                    f"existing value={existing.get('value_text')}, new value={obs.get('value_text')}"
                )
        elif obs_id in new_obs_by_id:
            existing = new_obs_by_id[obs_id]
            if _observation_canonical_tuple(existing) == _observation_canonical_tuple(obs):
                idempotent_replays.append(obs_id)
            else:
                errors.append(f"Duplicate incoming observation ID with conflicting content: {obs_id}")
        else:
            additions.append(obs_id)
            new_obs_by_id[obs_id] = obs

    # All known observations for parent and support lookups
    all_known_by_id = dict(baseline_by_id)
    all_known_by_id.update(new_obs_by_id)

    # Check parent linking, compatibility, and cycle detection
    for obs in new_obs_by_id.values():
        role = obs["analysis_role"]
        parent_id = obs.get("parent_observation_id")

        if role in ("reassay", "field_duplicate", "pulp_duplicate"):
            if not parent_id:
                errors.append(f"Observation {obs['observation_id']} ({role}) missing required parent_observation_id")
                continue

            if parent_id == obs["observation_id"]:
                errors.append(f"Observation {obs['observation_id']} has self-referencing parent link")
                continue

            if parent_id not in all_known_by_id:
                errors.append(f"Observation {obs['observation_id']} references nonexistent parent {parent_id}")
                continue

            parent_obs = all_known_by_id[parent_id]
            # Support and analyte compatibility
            if obs["hole_id"] != parent_obs["hole_id"]:
                errors.append(
                    f"Observation {obs['observation_id']} support mismatch with parent {parent_id}: "
                    f"hole_id {obs['hole_id']} != {parent_obs['hole_id']}"
                )
            if obs["from_m"] != parent_obs["from_m"] or obs["to_m"] != parent_obs["to_m"]:
                errors.append(
                    f"Observation {obs['observation_id']} support mismatch with parent {parent_id}: "
                    f"interval [{obs['from_m']}, {obs['to_m']}] != [{parent_obs['from_m']}, {parent_obs['to_m']}]"
                )
            if obs["analyte"] != parent_obs["analyte"]:
                errors.append(
                    f"Observation {obs['observation_id']} analyte mismatch with parent {parent_id}: "
                    f"{obs['analyte']} != {parent_obs['analyte']}"
                )

    # Cycle check in parent links
    def _has_cycle(start_id: str) -> bool:
        visited = set()
        curr = start_id
        while curr:
            if curr in visited:
                return True
            visited.add(curr)
            parent = all_known_by_id.get(curr, {}).get("parent_observation_id")
            curr = parent
        return False

    for obs_id in new_obs_by_id:
        if _has_cycle(obs_id):
            errors.append(f"Parent link cycle detected starting at observation {obs_id}")

    # Validate preferences: require preferred_observation_id, non-empty reason, and non-empty policy
    pref_by_key: dict[tuple, dict[str, Any]] = {}
    pref_by_obs_id: dict[str, dict[str, Any]] = {}
    for p_idx, pref in enumerate(prefs_list):
        pref_obs_id = pref.get("preferred_observation_id")
        reason = str(pref.get("reason", "")).strip()
        policy = str(pref.get("policy", "")).strip()

        if not pref_obs_id:
            errors.append(f"Preference #{p_idx} missing preferred_observation_id")
            continue
        if pref_obs_id not in all_known_by_id:
            errors.append(f"Preference references nonexistent observation {pref_obs_id}")
            continue
        if all_known_by_id[pref_obs_id]["analysis_role"] not in ("primary", "reassay"):
            errors.append(f"QAQC or duplicate observation {pref_obs_id} cannot be preferred")
            continue
        if not reason:
            errors.append(f"Preference for {pref_obs_id} missing required justification reason")
        if not policy:
            errors.append(f"Preference for {pref_obs_id} missing required governing policy citation")

        pref_by_obs_id[pref_obs_id] = pref
        # Key by support if available
        if "hole_id" in pref and "from_m" in pref and "to_m" in pref and "analyte" in pref:
            key = (
                str(pref["hole_id"]).strip(),
                str(pref["analyte"]).strip().lower(),
                str(_parse_decimal(pref["from_m"], "pref.from_m")),
                str(_parse_decimal(pref["to_m"], "pref.to_m")),
            )
            pref_by_key[key] = pref

    # Group all non-duplicate in-situ observations by support: (hole_id, analyte, from_m, to_m)
    # Deduplicate observations (baseline + unique additions)
    active_observations = list(norm_baseline) + [new_obs_by_id[k] for k in additions]

    support_groups: dict[tuple, list[dict[str, Any]]] = {}
    for obs in active_observations:
        key = (
            obs["hole_id"],
            obs["analyte"],
            str(obs["from_m"]),
            str(obs["to_m"]),
        )
        support_groups.setdefault(key, []).append(obs)

    typed_replacements: list[dict[str, Any]] = []
    typed_conflicts: list[dict[str, Any]] = []
    preferred_ids: list[str] = []

    for support_key, candidates in support_groups.items():
        hole_id, analyte, from_s, to_s = support_key
        primaries = [c for c in candidates if c["analysis_role"] == "primary"]
        reassays = [c for c in candidates if c["analysis_role"] == "reassay"]

        # Check if an explicit preference applies to this support
        matched_pref = pref_by_key.get(support_key)
        if not matched_pref:
            for c in candidates:
                if c["observation_id"] in pref_by_obs_id:
                    matched_pref = pref_by_obs_id[c["observation_id"]]
                    break

        if matched_pref:
            target_id = matched_pref["preferred_observation_id"]
            target_cand = next((c for c in candidates if c["observation_id"] == target_id), None)
            if not target_cand:
                errors.append(
                    f"Preferred observation {target_id} not among candidates for hole {hole_id}, "
                    f"analyte {analyte}, interval [{from_s}, {to_s}]"
                )
            else:
                preferred_ids.append(target_id)
                # Check if replacing a primary
                if primaries and target_cand["analysis_role"] == "reassay":
                    typed_replacements.append({
                        "hole_id": hole_id,
                        "analyte": analyte,
                        "from_m": str(from_s),
                        "to_m": str(to_s),
                        "old_primary_id": primaries[0]["observation_id"],
                        "preferred_observation_id": target_id,
                        "reason": matched_pref.get("reason"),
                        "policy": matched_pref.get("policy"),
                    })
        else:
            # No explicit preference:
            if len(primaries) > 1:
                # Conflicting primaries! Cannot auto-pick newest, largest, or average
                conflict_record = {
                    "hole_id": hole_id,
                    "analyte": analyte,
                    "from_m": str(from_s),
                    "to_m": str(to_s),
                    "candidate_ids": [p["observation_id"] for p in primaries],
                    "message": "Multiple conflicting primary observations require an explicit preference",
                }
                typed_conflicts.append(conflict_record)
                errors.append(
                    f"Conflicting primary results for hole {hole_id}, analyte {analyte}, "
                    f"interval [{from_s}, {to_s}] require explicit preference choice: "
                    f"{[p['observation_id'] for p in primaries]}"
                )
            elif len(primaries) == 1:
                # Unambiguous valid primary is preferred by default
                preferred_ids.append(primaries[0]["observation_id"])
            elif reassays:
                # Only reassays, no primary, and no preference -> reassay does NOT auto-become preferred
                warnings.append(
                    f"Reassay available for hole {hole_id}, analyte {analyte}, interval [{from_s}, {to_s}] "
                    f"without primary; not selected in preferred table without explicit preference"
                )

    # Check for interval overlap across selected preferred observations
    preferred_obs_lookup = {obs["observation_id"]: obs for obs in active_observations}
    hole_analyte_intervals: dict[tuple, list[dict[str, Any]]] = {}
    for p_id in preferred_ids:
        if p_id in preferred_obs_lookup:
            obs = preferred_obs_lookup[p_id]
            h_a_key = (obs["hole_id"], obs["analyte"])
            hole_analyte_intervals.setdefault(h_a_key, []).append(obs)

    for h_a_key, interval_list in hole_analyte_intervals.items():
        h_id, an = h_a_key
        # Sort intervals by from_m
        sorted_intervals = sorted(interval_list, key=lambda x: x["from_m"])
        for i in range(len(sorted_intervals) - 1):
            curr_obs = sorted_intervals[i]
            next_obs = sorted_intervals[i + 1]
            if curr_obs["to_m"] > next_obs["from_m"]:
                errors.append(
                    f"Interval overlap conflict on hole {h_id}, analyte {an}: "
                    f"{curr_obs['observation_id']} [{curr_obs['from_m']}, {curr_obs['to_m']}] overlaps "
                    f"{next_obs['observation_id']} [{next_obs['from_m']}, {next_obs['to_m']}]"
                )

    # Check QC completeness across all active observations
    crm_count = sum(1 for obs in active_observations if obs["analysis_role"] == "crm")
    blank_count = sum(1 for obs in active_observations if obs["analysis_role"] == "blank")
    dup_count = sum(1 for obs in active_observations if obs["analysis_role"] in ("field_duplicate", "pulp_duplicate"))

    if crm_count == 0:
        missing_qc_notes.append("No CRM (Certified Reference Material) observations present in dataset")
    if blank_count == 0:
        missing_qc_notes.append("No blank observations present in dataset")
    if dup_count == 0:
        missing_qc_notes.append("No field or pulp duplicate observations present in dataset")

    blocking = len(errors) > 0

    counts = {
        "total_incoming": len(norm_incoming),
        "valid_incoming": len(norm_incoming) - len([e for e in errors if "Row" in e]),
        "additions": len(additions),
        "idempotent_replays": len(idempotent_replays),
        "conflicts": len(typed_conflicts),
        "errors": len(errors),
        "warnings": len(warnings),
        "preferred_count": len(preferred_ids),
        "crm_count": crm_count,
        "blank_count": blank_count,
        "duplicate_count": dup_count,
    }

    typed_changes = {
        "additions": additions,
        "idempotent_replays": idempotent_replays,
        "replacements": typed_replacements,
        "conflicts": typed_conflicts,
    }

    result_provenance = {
        "baseline_sha256": baseline_sha256,
        "incoming_sha256": incoming_sha256,
        "preferences_sha256": preferences_sha256,
    }

    plan_body = {
        "baseline_sha256": baseline_sha256,
        "incoming_sha256": incoming_sha256,
        "preferences_sha256": preferences_sha256,
        "blocking": blocking,
        "errors": errors,
        "warnings": warnings,
        "missing_qc_notes": missing_qc_notes,
        "formal_resource_ready": False,
        "counts": counts,
        "typed_changes": typed_changes,
        "preferred_observation_ids": sorted(preferred_ids),
        "result_provenance": result_provenance,
    }

    plan_sha256 = digest(plan_body)
    plan_envelope = dict(plan_body)
    plan_envelope["plan_sha256"] = plan_sha256

    return plan_envelope


def apply_update(
    plan: Mapping[str, Any],
    baseline: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    incoming: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    preferences: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Apply a validated plan to baseline and incoming observations.

    Refuses blocking issues, stale baseline/incoming/preferences/plan mismatch.
    Returns merged immutable records, preferred table, and audit trail.
    Does not mutate caller inputs.
    """
    if plan.get("blocking", False) or len(plan.get("errors", [])) > 0:
        raise ValueError(f"Refusing to apply blocked plan with errors: {plan.get('errors')}")

    # Recheck plan canonical digest
    plan_copy = dict(plan)
    stored_hash = plan_copy.pop("plan_sha256", None)
    expected_hash = digest(plan_copy)
    if stored_hash != expected_hash:
        raise ValueError(f"Plan hash mismatch: stored={stored_hash}, calculated={expected_hash}")

    # Recheck inputs hashes to prevent stale or race modifications
    baseline_list = _extract_observations(baseline)
    incoming_list = _extract_observations(incoming)
    prefs_list = _extract_preferences(preferences)

    cur_baseline_sha256 = digest(baseline_list)
    cur_incoming_sha256 = digest(incoming_list)
    cur_prefs_sha256 = digest(prefs_list)

    if cur_baseline_sha256 != plan.get("baseline_sha256"):
        raise ValueError("Stale baseline input mismatch between plan and apply")
    if cur_incoming_sha256 != plan.get("incoming_sha256"):
        raise ValueError("Stale incoming input mismatch between plan and apply")
    if cur_prefs_sha256 != plan.get("preferences_sha256"):
        raise ValueError("Stale preferences input mismatch between plan and apply")

    # Normalize incoming and baseline
    norm_incoming = normalize_observations(incoming_list)
    norm_baseline = normalize_observations(baseline_list)

    baseline_by_id = {obs["observation_id"]: obs for obs in norm_baseline}

    # Merged observations: keep all baseline + non-replayed new incoming observations
    merged_observations: list[dict[str, Any]] = copy.deepcopy(norm_baseline)
    for obs in norm_incoming:
        obs_id = obs["observation_id"]
        if obs_id not in baseline_by_id:
            merged_observations.append(copy.deepcopy(obs))
            baseline_by_id[obs_id] = obs

    # Construct preferred table
    preferred_ids_set = set(plan.get("preferred_observation_ids", []))
    preferred_table: list[dict[str, Any]] = [
        copy.deepcopy(obs)
        for obs in merged_observations
        if obs["observation_id"] in preferred_ids_set
    ]

    # Sort preferred table deterministically: hole_id, analyte, from_m
    preferred_table.sort(key=lambda x: (x["hole_id"], x["analyte"], _parse_decimal(x["from_m"], "from_m")))

    audit = {
        "plan_sha256": stored_hash,
        "baseline_sha256": cur_baseline_sha256,
        "incoming_sha256": cur_incoming_sha256,
        "preferences_sha256": cur_prefs_sha256,
        "counts": copy.deepcopy(plan.get("counts", {})),
        "typed_changes": copy.deepcopy(plan.get("typed_changes", {})),
        "missing_qc_notes": copy.deepcopy(plan.get("missing_qc_notes", [])),
        "formal_resource_ready": False,
    }

    return {
        "merged_observations": merged_observations,
        "preferred_table": preferred_table,
        "audit": audit,
    }
