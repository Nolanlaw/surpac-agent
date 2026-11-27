"""Authoritative draft blast engineering proposal generation.

This module intentionally performs only engineering bookkeeping and checks. It
does not synthesize energetic materials, chemistry, or field-approved plans.
"""

import math
from collections.abc import Mapping, Sequence

from .phase3_inputs import finite, identifier, integer, positive, provenance, vector
from .spatial_contracts import content_fingerprint

_APPROVAL = "DRAFT_AWAITING_LICENSED_ENGINEER_SIGNOFF"
_PATTERNS = ("rectangular", "staggered")
_FIRING_PATTERNS = (
    "row_by_row",
    "v_cut",
    "echelon",
    "diagonal_regular",
    "diagonal_zigzag",
)


def _require_sequence(value, name):
    if isinstance(value, (str, bytes, bytearray)) or not isinstance(value, Sequence):
        raise ValueError(f"{name} must be a sequence")
    return value


def _require_nonempty_sequence(value, name):
    values = _require_sequence(value, name)
    if len(values) == 0:
        raise ValueError(f"{name} must be non-empty")
    return values


def _require_bool(value, name):
    if type(value) is not bool:
        raise ValueError(f"{name} must be a bool")
    return value


def _require_id(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return identifier(value, name)


def _require_vector3(value, name):
    out = vector(value, name)
    if len(out) != 3:
        raise ValueError(f"{name} must be a 3-vector")
    return [finite(component, name) for component in out]


def draft_blast_proposal(
    *,
    holes,
    burden_m,
    spacing_m,
    bench_height_m,
    hole_diameter_mm,
    stemming_m,
    bulk_product_density_g_cm3,
    rock_density_t_per_m3,
    subdrill_m=0.0,
    pattern="rectangular",
    water_present=False,
    water_resistant_product=False,
    drilling_deviation_m=0.1,
    relative_weight_strength=100.0,
    rock_factor_a=7.0,
    firing_pattern="echelon",
    hole_delay_ms=17,
    row_delay_ms=42,
    base_delay_ms=0,
    downhole_delay_ms=500,
    deck_count=1,
    vibration_sites=(),
    package_id=None,
    project_id=None,
    product_name="COMMERCIAL_BULK_PRODUCT",
):
    holes_seq = _require_nonempty_sequence(holes, "holes")
    sites_seq = _require_sequence(vibration_sites, "vibration_sites")

    pattern = pattern if isinstance(pattern, str) else pattern
    if pattern not in _PATTERNS:
        raise ValueError(f"pattern must be one of {_PATTERNS}")
    if firing_pattern not in _FIRING_PATTERNS:
        raise ValueError(f"firing_pattern must be one of {_FIRING_PATTERNS}")

    burden = positive(burden_m, "burden_m")
    spacing = positive(spacing_m, "spacing_m")
    bench = positive(bench_height_m, "bench_height_m")
    diameter = positive(hole_diameter_mm, "hole_diameter_mm")
    stemming = finite(stemming_m, "stemming_m", minimum=0.0)
    bulk_density = positive(bulk_product_density_g_cm3, "bulk_product_density_g_cm3")
    rock_density = positive(rock_density_t_per_m3, "rock_density_t_per_m3")
    subdrill = finite(subdrill_m, "subdrill_m", minimum=0.0)
    deviation = finite(drilling_deviation_m, "drilling_deviation_m", minimum=0.0)
    rws = positive(relative_weight_strength, "relative_weight_strength")
    rock_factor = positive(rock_factor_a, "rock_factor_a")

    water_present = _require_bool(water_present, "water_present")
    water_resistant_product = _require_bool(
        water_resistant_product, "water_resistant_product"
    )

    hole_delay = integer(hole_delay_ms, "hole_delay_ms", minimum=0)
    row_delay = integer(row_delay_ms, "row_delay_ms", minimum=0)
    base_delay = integer(base_delay_ms, "base_delay_ms", minimum=0)
    downhole_delay = integer(downhole_delay_ms, "downhole_delay_ms", minimum=0)
    decks = integer(deck_count, "deck_count", minimum=1)

    if deviation >= burden:
        raise ValueError("drilling_deviation_m must be less than burden_m")

    if not isinstance(product_name, str) or not product_name.strip():
        raise ValueError("product_name must be a non-empty string")
    product = product_name.strip()

    pkg_input = _require_id(package_id, "package_id") if package_id is not None else None
    proj_input = _require_id(project_id, "project_id") if project_id is not None else None

    hole_schedule = []
    seen_hole_ids = set()
    for idx, raw in enumerate(holes_seq):
        if not isinstance(raw, Mapping):
            raise ValueError(f"holes[{idx}] must be a mapping")
        hole_id = _require_id(raw.get("hole_id"), f"holes[{idx}].hole_id")
        if hole_id in seen_hole_ids:
            raise ValueError(f"duplicate hole_id: {hole_id}")
        seen_hole_ids.add(hole_id)

        row_index = integer(raw.get("row_index"), f"holes[{idx}].row_index", minimum=0)
        col_index = integer(raw.get("col_index"), f"holes[{idx}].col_index", minimum=0)
        collar = _require_vector3(raw.get("collar_xyz"), f"holes[{idx}].collar_xyz")
        toe = _require_vector3(raw.get("toe_xyz"), f"holes[{idx}].toe_xyz")
        geometric_length = positive(
            raw.get("geometric_length_m"), f"holes[{idx}].geometric_length_m"
        )

        charge_length = geometric_length - stemming
        if charge_length <= 0.0:
            raise ValueError(
                f"holes[{idx}].charge_length_m must be positive after stemming"
            )

        charge_mass = (
            (math.pi / 4.0)
            * ((diameter / 1000.0) ** 2)
            * charge_length
            * (bulk_density * 1000.0)
        )
        hole_schedule.append(
            {
                "hole_id": hole_id,
                "row_index": row_index,
                "col_index": col_index,
                "collar_xyz": collar,
                "toe_xyz": toe,
                "geometric_length_m": geometric_length,
                "charge_length_m": charge_length,
                "charge_mass_kg": charge_mass,
                "per_deck_charge_kg": charge_mass / decks,
            }
        )

    cols = [hole["col_index"] for hole in hole_schedule]
    min_col = min(cols)
    max_col = max(cols)
    center_col = (min_col + max_col) / 2.0

    events = []
    deck_step = max(hole_delay, 9) if decks > 1 else 0
    for hole in hole_schedule:
        row = hole["row_index"]
        col = hole["col_index"]
        if firing_pattern == "row_by_row":
            surface_delay = row * row_delay
        elif firing_pattern == "v_cut":
            surface_delay = row * row_delay + round(abs(col - center_col) * hole_delay)
        elif firing_pattern == "echelon":
            surface_delay = row * row_delay + col * hole_delay
        elif firing_pattern == "diagonal_regular":
            surface_delay = row * row_delay + (row + col) * hole_delay
        else:
            surface_delay = (
                row * row_delay
                + (col if row % 2 == 0 else max_col - col) * hole_delay
            )

        firing_time = base_delay + downhole_delay + surface_delay
        hole["surface_delay_ms"] = surface_delay
        hole["firing_time_ms"] = firing_time

        if decks == 1:
            events.append((firing_time, hole["charge_mass_kg"], hole["hole_id"]))
        else:
            for deck in range(decks):
                events.append(
                    (
                        firing_time + deck * deck_step,
                        hole["per_deck_charge_kg"],
                        hole["hole_id"],
                    )
                )

    events.sort(key=lambda item: (item[0], item[2]))
    unique_times = sorted({event[0] for event in events})
    event_count = len(events)

    left = 0
    right = 0
    best_sum = -1.0
    best_start = None
    best_ids = []
    for t in unique_times:
        while left < event_count and events[left][0] < t:
            left += 1
        if right < left:
            right = left
        while right < event_count and events[right][0] <= t + 8:
            right += 1
        window_sum = math.fsum(events[i][1] for i in range(left, right))
        if best_start is None or window_sum > best_sum:
            best_sum = window_sum
            best_start = t
            best_ids = sorted({events[i][2] for i in range(left, right)})

    critical_window = [best_start, best_start + 8]
    total_duration = max(event[0] for event in events)

    v0 = burden * spacing * bench
    total_rock_volume = v0 * len(hole_schedule)
    total_rock_tonnes = total_rock_volume * rock_density
    total_charge = math.fsum(hole["charge_mass_kg"] for hole in hole_schedule)
    total_drilling = math.fsum(hole["geometric_length_m"] for hole in hole_schedule)
    powder_factor_m3 = total_charge / total_rock_volume
    powder_factor_t = total_charge / total_rock_tonnes

    site_results = []
    seen_site_ids = set()
    for idx, raw in enumerate(sites_seq):
        if not isinstance(raw, Mapping):
            raise ValueError(f"vibration_sites[{idx}] must be a mapping")
        site_id = _require_id(raw.get("site_id"), f"vibration_sites[{idx}].site_id")
        if site_id in seen_site_ids:
            raise ValueError(f"duplicate site_id: {site_id}")
        seen_site_ids.add(site_id)

        distance = positive(raw.get("distance_m"), f"vibration_sites[{idx}].distance_m")
        usbm_k = positive(raw.get("usbm_k"), f"vibration_sites[{idx}].usbm_k")
        usbm_beta = positive(raw.get("usbm_beta"), f"vibration_sites[{idx}].usbm_beta")
        ppv_limit = positive(
            raw.get("ppv_limit_mm_s"), f"vibration_sites[{idx}].ppv_limit_mm_s"
        )

        scaled_distance = distance / math.sqrt(best_sum)
        predicted_ppv = usbm_k * (scaled_distance ** (-usbm_beta))
        compliant = predicted_ppv <= ppv_limit
        max_allowable = (
            distance
            / ((ppv_limit / usbm_k) ** (-1.0 / usbm_beta))
        ) ** 2
        site_results.append(
            {
                "site_id": site_id,
                "distance_m": distance,
                "usbm_k": usbm_k,
                "usbm_beta": usbm_beta,
                "ppv_limit_mm_s": ppv_limit,
                "scaled_distance": scaled_distance,
                "predicted_ppv_mm_s": predicted_ppv,
                "compliant": compliant,
                "max_allowable_charge_kg": max_allowable,
            }
        )

    all_sites_compliant = all(site["compliant"] for site in site_results)

    hole_count = len(hole_schedule)
    mean_q = total_charge / hole_count
    mean_L = math.fsum(hole["charge_length_m"] for hole in hole_schedule) / hole_count
    x50_cm = (
        rock_factor
        * ((v0 / mean_q) ** 0.8)
        * (mean_q ** (1.0 / 6.0))
        * ((115.0 / rws) ** (19.0 / 30.0))
    )
    n = (
        (2.2 - 14.0 * burden / diameter)
        * math.sqrt(0.5 * (1.0 + spacing / burden))
        * (1.0 - deviation / burden)
        * (mean_L / bench)
        * (1.1 if pattern == "staggered" else 1.0)
    )
    if n <= 0:
        raise ValueError("Kuz-Ram uniformity index n must be positive")

    xc_cm = x50_cm / (math.log(2.0) ** (1.0 / n))
    x80_cm = xc_cm * ((-math.log(0.2)) ** (1.0 / n))
    passing_10cm = 100.0 * (1.0 - math.exp(-((10.0 / xc_cm) ** n)))
    oversize_50cm = 100.0 * math.exp(-((50.0 / xc_cm) ** n))

    checks = []
    tb_ratio = stemming / burden
    hb_ratio = bench / burden
    sb_ratio = spacing / burden

    if tb_ratio < 0.7:
        checks.append(
            {
                "check": "stemming_to_burden_ratio",
                "severity": "CRITICAL",
                "message": f"stemming/burden ratio {tb_ratio:.3f} is below 0.7",
            }
        )
    elif tb_ratio < 1.0:
        checks.append(
            {
                "check": "stemming_to_burden_ratio",
                "severity": "ADVISORY",
                "message": f"stemming/burden ratio {tb_ratio:.3f} is below 1.0",
            }
        )

    min_stemming = 20.0 * (diameter / 1000.0)
    if stemming < min_stemming:
        checks.append(
            {
                "check": "stemming_to_diameter_ratio",
                "severity": "HIGH",
                "message": (
                    f"stemming {stemming:.3f} m is below 20 hole diameters "
                    f"({min_stemming:.3f} m)"
                ),
            }
        )

    if hb_ratio < 2.0:
        checks.append(
            {
                "check": "stiffness_ratio",
                "severity": "HIGH",
                "message": f"bench/burden stiffness ratio {hb_ratio:.3f} is below 2.0",
            }
        )
    elif hb_ratio < 3.0:
        checks.append(
            {
                "check": "stiffness_ratio",
                "severity": "ADVISORY",
                "message": f"bench/burden stiffness ratio {hb_ratio:.3f} is below 3.0",
            }
        )

    if sb_ratio < 1.0 or sb_ratio > 2.0:
        checks.append(
            {
                "check": "spacing_to_burden_ratio",
                "severity": "HIGH",
                "message": f"spacing/burden ratio {sb_ratio:.3f} is outside [1.0, 2.0]",
            }
        )

    if water_present and not water_resistant_product:
        checks.append(
            {
                "check": "wet_hole_product_compatibility",
                "severity": "CRITICAL",
                "message": "water is present but product is not water-resistant",
            }
        )

    if n < 0.7 or n > 2.0:
        checks.append(
            {
                "check": "kuz_ram_uniformity_bounds",
                "severity": "ADVISORY",
                "message": f"Kuz-Ram uniformity index n={n:.3f} is outside [0.7, 2.0]",
            }
        )

    for site in site_results:
        if not site["compliant"]:
            checks.append(
                {
                    "check": f"vibration_ppv_limit:{site['site_id']}",
                    "severity": "CRITICAL",
                    "message": (
                        f"predicted PPV {site['predicted_ppv_mm_s']:.3f} mm/s "
                        f"exceeds limit {site['ppv_limit_mm_s']:.3f} mm/s"
                    ),
                }
            )

    overall_passed = not any(
        check["severity"] in ("CRITICAL", "HIGH") for check in checks
    )

    result = {
        "approval_status": _APPROVAL,
        "approved_for_field_use": False,
        "requires_licensed_blaster_signature": True,
        "product_name": product,
        "design_summary": {
            "hole_count": hole_count,
            "pattern": pattern,
            "firing_pattern": firing_pattern,
            "deck_count": decks,
            "burden_m": burden,
            "spacing_m": spacing,
            "bench_height_m": bench,
            "subdrill_m": subdrill,
            "hole_diameter_mm": diameter,
            "stemming_m": stemming,
            "stemming_to_burden_ratio": tb_ratio,
            "stiffness_ratio": hb_ratio,
            "spacing_to_burden_ratio": sb_ratio,
            "total_drilling_m": total_drilling,
            "total_charge_kg": total_charge,
            "total_rock_volume_m3": total_rock_volume,
            "total_rock_tonnes": total_rock_tonnes,
            "powder_factor_kg_per_m3": powder_factor_m3,
            "powder_factor_kg_per_t": powder_factor_t,
        },
        "timing_analysis": {
            "firing_pattern": firing_pattern,
            "hole_delay_ms": hole_delay,
            "row_delay_ms": row_delay,
            "base_delay_ms": base_delay,
            "downhole_delay_ms": downhole_delay,
            "deck_count": decks,
            "deck_delay_ms": deck_step,
            "total_duration_ms": total_duration,
            "max_charge_per_8ms_window_kg": best_sum,
            "critical_window_ms": critical_window,
            "critical_hole_ids": best_ids,
            "firing_events_count": event_count,
        },
        "vibration_assessment": {
            "sites": site_results,
            "all_sites_compliant": all_sites_compliant,
        },
        "fragmentation_kuz_ram": {
            "x50_cm": x50_cm,
            "xc_cm": xc_cm,
            "x80_cm": x80_cm,
            "uniformity_index_n": n,
            "passing_10cm_pct": passing_10cm,
            "oversize_50cm_pct": oversize_50cm,
            "rock_factor_a": rock_factor,
            "relative_weight_strength": rws,
        },
        "hole_schedule": hole_schedule,
        "compliance_checks": checks,
        "overall_engineering_checks_passed": overall_passed,
    }

    proposal_hash = content_fingerprint(result)
    pkg_id = pkg_input or f"BLAST-{proposal_hash[:16]}"
    proj_id = proj_input or "UNASSIGNED_PROJECT"

    result["audit_package_template"] = {
        "payload": {
            "package_id": pkg_id,
            "project_id": proj_id,
            "approval_status": _APPROVAL,
            "proposal_sha256": proposal_hash,
            "engineer": {
                "name": "",
                "license_id": "",
                "licensing_authority": "",
                "signed_at": "",
            },
            "source_holes": [
                {"hole_id": hole["hole_id"], "source_ref": "", "source_sha256": ""}
                for hole in hole_schedule
            ],
            "survey_deviations": [],
            "bmm": [],
        },
        "signature": {"key_id": "", "signature_b64": ""},
    }

    prov_payload = {
        "source": "surpac_bridge.blast_engineering.draft_blast_proposal",
        "proposal_sha256": proposal_hash,
        "package_id": pkg_id,
        "project_id": proj_id,
    }
    try:
        prov = provenance(
            "surpac_bridge.blast_engineering.draft_blast_proposal",
            proposal_sha256=proposal_hash,
            package_id=pkg_id,
            project_id=proj_id,
        )
    except TypeError:
        try:
            prov = provenance(**prov_payload)
        except TypeError:
            prov = prov_payload
    result["provenance"] = prov

    return result
