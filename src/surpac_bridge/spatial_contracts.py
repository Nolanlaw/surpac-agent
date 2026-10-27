import copy
import hashlib
import heapq
import json
import math
from typing import Any, Dict, Iterable, List, Optional, Tuple, Union


def content_fingerprint(value: Any) -> str:
    """Compute a stable SHA256 hex digest of a JSON-serializable value.

    Rejects NaN and Infinity values.
    Canonical JSON sorting guarantees deterministic representation.
    """
    try:
        canonical_json = json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    except (ValueError, TypeError) as exc:
        raise ValueError(f"Value cannot be canonicalized to valid JSON: {exc}") from exc

    return hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()


def plan_recompute(
    nodes: Dict[str, Dict[str, Any]],
    previous: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Determine deterministic build order, signatures, recomputations, and reuses.

    Parameters:
        nodes: Mapping of node name to {
            "depends": [other node names],
            "recipe": JSON-serializable value,
            "inputs": {input_name: content_sha256}
        }
        previous: Optional mapping of node names to previous signature hex strings.

    Returns:
        dict with keys:
            "signatures": {node_name: fingerprint_hex}
            "order": [topological node names]
            "recompute": [node names to recompute]
            "reuse": [node names that can be safely reused]
            "reasons": {node_name: explanation_string}
    """
    if not isinstance(nodes, dict):
        raise TypeError("nodes must be a dictionary mapping node names to specs")

    if previous is None:
        previous = {}
    elif not isinstance(previous, dict):
        raise TypeError("previous must be a dictionary or None")

    # 1. Validate dependencies and detect missing predecessors
    dependents: Dict[str, List[str]] = {name: [] for name in nodes}
    in_degree: Dict[str, int] = {name: 0 for name in nodes}

    for name, spec in nodes.items():
        deps = spec.get("depends", [])
        for dep in deps:
            if dep not in nodes:
                raise ValueError(
                    f"Missing predecessor: node '{name}' depends on unknown node '{dep}'"
                )
            dependents[dep].append(name)
            in_degree[name] += 1

    # 2. Deterministic topological sort (Kahn's algorithm with min-heap)
    ready = [name for name in sorted(nodes.keys()) if in_degree[name] == 0]
    heapq.heapify(ready)
    order: List[str] = []

    while ready:
        current = heapq.heappop(ready)
        order.append(current)
        for successor in sorted(dependents[current]):
            in_degree[successor] -= 1
            if in_degree[successor] == 0:
                heapq.heappush(ready, successor)

    if len(order) < len(nodes):
        cycle_nodes = sorted([name for name in nodes if in_degree[name] > 0])
        raise ValueError(f"Cycle detected in dependency graph among nodes: {cycle_nodes}")

    # 3. Compute hierarchical signatures along topological order
    signatures: Dict[str, str] = {}
    for name in order:
        spec = nodes[name]
        deps = sorted(spec.get("depends", []))
        dep_signatures = {dep: signatures[dep] for dep in deps}
        inputs = spec.get("inputs", {})
        if not isinstance(inputs, dict):
            raise TypeError(f"Node '{name}' inputs must be a dictionary")

        payload = {
            "recipe": spec.get("recipe"),
            "inputs": inputs,
            "dependencies": dep_signatures,
        }
        signatures[name] = content_fingerprint(payload)

    # 4. Determine recompute vs reuse and explain reasons
    recompute: List[str] = []
    reuse: List[str] = []
    reasons: Dict[str, str] = {}
    recompute_set = set()

    for name in order:
        spec = nodes[name]
        deps = sorted(spec.get("depends", []))
        changed_deps = [dep for dep in deps if dep in recompute_set]

        if name not in previous:
            recompute.append(name)
            recompute_set.add(name)
            reasons[name] = "new node / no previous signature"
        elif changed_deps:
            recompute.append(name)
            recompute_set.add(name)
            reasons[name] = f"dependency recomputed: {', '.join(changed_deps)}"
        elif signatures[name] != previous[name]:
            recompute.append(name)
            recompute_set.add(name)
            reasons[name] = "signature mismatch: recipe or input modified"
        else:
            reuse.append(name)
            reasons[name] = "signature matched previous build"

    return {
        "signatures": signatures,
        "order": order,
        "recompute": recompute,
        "reuse": reuse,
        "reasons": reasons,
    }


def _extract_coordinates(record: Dict[str, Any]) -> Optional[Tuple[float, ...]]:
    """Extract coordinates tuple from record if present, or None."""
    if "coords" in record and record["coords"] is not None:
        if len(record["coords"]) not in (2, 3):
            raise ValueError("Supplied coordinates must have dimension 2 or 3")
        return tuple(float(c) for c in record["coords"])
    if "coordinates" in record and record["coordinates"] is not None:
        if len(record["coordinates"]) not in (2, 3):
            raise ValueError("Supplied coordinates must have dimension 2 or 3")
        return tuple(float(c) for c in record["coordinates"])
    if "x" in record and "y" in record and record["x"] is not None and record["y"] is not None:
        z = record.get("z")
        if z is not None:
            return (float(record["x"]), float(record["y"]), float(z))
        return (float(record["x"]), float(record["y"]))
    if "easting" in record and "northing" in record and record["easting"] is not None and record["northing"] is not None:
        elev = record.get("elevation")
        if elev is not None:
            return (float(record["easting"]), float(record["northing"]), float(elev))
        return (float(record["easting"]), float(record["northing"]))
    if "longitude" in record and "latitude" in record and record["longitude"] is not None and record["latitude"] is not None:
        return (float(record["longitude"]), float(record["latitude"]))
    return None


def group_geochemical_observations(records: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    """Group geochemical observations into unique sample sites.

    Preserves every observation without destructive value mutations or imputation.
    Flags within-method duplicates and reports cross-method multiplicity.
    Flags discordant coordinates without repairing.
    """
    if not isinstance(records, (list, tuple, Iterable)):
        raise TypeError("records must be an iterable of dictionaries")

    identity_fields = ("sample_id", "method", "source_id", "source_record_id")
    sites_map: Dict[str, Dict[str, Any]] = {}
    observations: List[Dict[str, Any]] = []
    obs_id_counts: Dict[str, int] = {}

    for record in records:
        if not isinstance(record, dict):
            raise TypeError(f"Observation record must be a dict, got {type(record)}")

        for field in identity_fields:
            val = record.get(field)
            if val is None or (isinstance(val, str) and not val.strip()):
                raise ValueError(
                    f"Record missing required identity field '{field}': {record}"
                )

        sample_id = str(record["sample_id"]).strip()
        method = str(record["method"]).strip()
        source_id = str(record["source_id"]).strip()
        source_record_id = str(record["source_record_id"]).strip()

        base_obs_id = "obs-" + content_fingerprint([source_id,source_record_id,method,sample_id])
        obs_id_counts[base_obs_id] = obs_id_counts.get(base_obs_id, 0) + 1
        obs_id = (
            base_obs_id
            if obs_id_counts[base_obs_id] == 1
            else f"{base_obs_id}#{obs_id_counts[base_obs_id]}"
        )

        obs_copy = copy.deepcopy(record)
        obs_copy["observation_id"] = obs_id
        observations.append(obs_copy)

        if sample_id not in sites_map:
            sites_map[sample_id] = {
                "sample_id": sample_id,
                "observation_ids": [],
                "observations": [],
                "methods": set(),
                "method_counts": {},
                "supplied_coordinates": [],
                "discordant_coordinates": False,
            }

        site = sites_map[sample_id]
        site["observation_ids"].append(obs_id)
        site["observations"].append(obs_copy)
        site["methods"].add(method)
        site["method_counts"][method] = site["method_counts"].get(method, 0) + 1

        coords = _extract_coordinates(record)
        if coords is not None:
            if not all(math.isfinite(v) for v in coords):
                raise ValueError("Nonfinite supplied observation coordinate")
            site["supplied_coordinates"].append(coords)

    # Post-process sites: check coordinates, multiplicity, duplicates, flags
    processed_sites: Dict[str, Dict[str, Any]] = {}
    for sample_id, site in sorted(sites_map.items()):
        supplied_coords = site["supplied_coordinates"]
        discordant = False
        final_coords: Optional[Tuple[float, ...]] = None

        if supplied_coords:
            first_c = supplied_coords[0]
            final_coords = first_c
            for other_c in supplied_coords[1:]:
                if len(other_c) != len(first_c) or any(
                    abs(a - b) > 1e-6 for a, b in zip(first_c, other_c)
                ):
                    discordant = True
                    final_coords = None
                    break

        methods_sorted = sorted(site["methods"])
        cross_method_multiplicity = len(methods_sorted) > 1
        within_method_duplicates = [
            m for m, count in sorted(site["method_counts"].items()) if count > 1
        ]
        has_within_method_duplicates = len(within_method_duplicates) > 0

        flags = []
        if discordant:
            flags.append("discordant_coordinates")
        if cross_method_multiplicity:
            flags.append("cross_method_multiplicity")
        if has_within_method_duplicates:
            flags.append("within_method_duplicates")

        processed_sites[sample_id] = {
            "sample_id": sample_id,
            "observation_ids": site["observation_ids"],
            "observations": site["observations"],
            "methods": methods_sorted,
            "method_counts": site["method_counts"],
            "cross_method_multiplicity": cross_method_multiplicity,
            "has_within_method_duplicates": has_within_method_duplicates,
            "within_method_duplicates": within_method_duplicates,
            "coordinates": final_coords,
            "supplied_coordinates": supplied_coords,
            "discordant_coordinates": discordant,
            "flags": flags,
        }

    return {
        "site_count": len(processed_sites),
        "observation_count": len(observations),
        "sites": processed_sites,
        "observations": observations,
    }


def _normalize_optional_attribute(val: Any) -> Optional[float]:
    """Normalize missing values (-99, empty string, None) to None."""
    if val is None or val == "":
        return None
    try:
        fval = float(val)
    except (ValueError, TypeError) as exc:
        raise ValueError(f"Invalid attribute value: {val}") from exc

    if not math.isfinite(fval):
        raise ValueError(f"Nonfinite attribute field: {val}")
    if abs(fval - (-99.0)) < 1e-6:
        return None
    return fval


def compare_block_versions(
    before: Iterable[Dict[str, Any]],
    after: Iterable[Dict[str, Any]],
    geometry_decimals: int = 6,
    attribute_tolerance: float = 1e-9,
) -> Dict[str, Any]:
    """Compare two block model versions based on exact quantized geometry.

    Joins by quantized centroid and extents tuple.
    Rejects duplicate geometry identity, invalid extents, fractions outside [0, 1], and nonfinite fields.
    Normalizes -99 or empty grade/density to None (null).
    Separately tracks domain support volume and grade changes.
    Makes NO resource, tonnage, or contained-metal claims.
    """

    def parse_blocks(block_list: Iterable[Dict[str, Any]], label: str) -> Dict[Tuple, Dict[str, Any]]:
        parsed: Dict[Tuple, Dict[str, Any]] = {}
        for rec in block_list:
            if not isinstance(rec, dict):
                raise TypeError(f"Block record must be dict, got {type(rec)}")

            for geo_field in ("_xcen", "_ycen", "_zcen", "_xext", "_yext", "_zext"):
                if geo_field not in rec or rec[geo_field] is None:
                    raise ValueError(f"Block missing geometry field '{geo_field}' in {label}")
                v = float(rec[geo_field])
                if not math.isfinite(v):
                    raise ValueError(f"Nonfinite geometry field '{geo_field}' in {label}: {v}")

            xext = float(rec["_xext"])
            yext = float(rec["_yext"])
            zext = float(rec["_zext"])
            if xext <= 0 or yext <= 0 or zext <= 0:
                raise ValueError(f"Invalid non-positive extents in {label}: ({xext}, {yext}, {zext})")

            ore_fraction = float(rec.get("ore_fraction", 0.0))
            if not math.isfinite(ore_fraction) or ore_fraction < 0.0 or ore_fraction > 1.0:
                raise ValueError(f"Invalid ore_fraction outside [0, 1] in {label}: {ore_fraction}")

            key = (
                round(float(rec["_xcen"]), geometry_decimals),
                round(float(rec["_ycen"]), geometry_decimals),
                round(float(rec["_zcen"]), geometry_decimals),
                round(xext, geometry_decimals),
                round(yext, geometry_decimals),
                round(zext, geometry_decimals),
            )

            if key in parsed:
                raise ValueError(f"Duplicate geometry identity detected in {label}: {key}")

            total_volume = xext * yext * zext
            supported_volume = total_volume * ore_fraction
            zn_pct = _normalize_optional_attribute(rec.get("zn_pct"))
            bd_meas = _normalize_optional_attribute(rec.get("bd_meas"))

            n_holes_raw = rec.get("n_holes")
            n_holes = None
            if n_holes_raw is not None and n_holes_raw != "":
                n_holes_f = float(n_holes_raw)
                if not math.isfinite(n_holes_f):
                    raise ValueError("Nonfinite n_holes field")
                if abs(n_holes_f - (-99.0)) >= 1e-6:
                    if n_holes_f<0 or not n_holes_f.is_integer():
                        raise ValueError("Hole support count must be a nonnegative integer")
                    n_holes = int(n_holes_f)

            parsed[key] = {
                "block_index": rec.get("block_index"),
                "key": key,
                "total_volume": total_volume,
                "ore_fraction": ore_fraction,
                "supported_volume": supported_volume,
                "zn_pct": zn_pct,
                "bd_meas": bd_meas,
                "n_holes": n_holes,
            }
        return parsed

    before_dict = parse_blocks(before, "before")
    after_dict = parse_blocks(after, "after")

    all_keys = sorted(set(before_dict.keys()) | set(after_dict.keys()))
    cells: List[Dict[str, Any]] = []

    matched_count = 0
    unmatched_before_count = 0
    unmatched_after_count = 0
    new_support_count = 0
    lost_support_count = 0
    support_changed_count = 0
    grade_changed_count = 0
    estimate_missing_count = 0
    data_same_count = 0
    density_changed_count = 0
    density_availability_changed_count = 0
    support_count_changed_count = 0

    for key in all_keys:
        in_before = key in before_dict
        in_after = key in after_dict
        b_rec = before_dict.get(key)
        a_rec = after_dict.get(key)

        geometry_info = {
            "_xcen": key[0],
            "_ycen": key[1],
            "_zcen": key[2],
            "_xext": key[3],
            "_yext": key[4],
            "_zext": key[5],
        }

        classifications: List[str] = []

        if in_before and in_after:
            matched_count += 1
            b_idx = b_rec["block_index"]
            a_idx = a_rec["block_index"]
            b_frac = b_rec["ore_fraction"]
            a_frac = a_rec["ore_fraction"]
            d_frac = a_frac - b_frac

            b_supp_vol = b_rec["supported_volume"]
            a_supp_vol = a_rec["supported_volume"]
            d_supp_vol = a_supp_vol - b_supp_vol

            b_zn = b_rec["zn_pct"]
            a_zn = a_rec["zn_pct"]
            d_zn = (a_zn - b_zn) if (a_zn is not None and b_zn is not None) else None

            b_bd = b_rec["bd_meas"]
            a_bd = a_rec["bd_meas"]
            d_bd = (a_bd - b_bd) if (a_bd is not None and b_bd is not None) else None

            if abs(d_frac) > attribute_tolerance:
                classifications.append("support_changed")
                if b_frac == 0.0 and a_frac > 0.0:
                    classifications.append("new_support")
                elif b_frac > 0.0 and a_frac == 0.0:
                    classifications.append("lost_support")

            if b_zn is None or a_zn is None:
                classifications.append("estimate_missing")
            elif abs(d_zn) > attribute_tolerance:
                classifications.append("grade_changed")

            if b_bd is not None and a_bd is not None and abs(d_bd) > attribute_tolerance:
                classifications.append("density_changed")
            elif (b_bd is None) != (a_bd is None):
                classifications.append("density_availability_changed")
            if b_rec["n_holes"] != a_rec["n_holes"]:
                classifications.append("support_count_changed")

            # Check if all relevant data is identical
            frac_same = abs(d_frac) <= attribute_tolerance
            grade_same = (b_zn is None and a_zn is None) or (
                b_zn is not None and a_zn is not None and abs(d_zn) <= attribute_tolerance
            )
            density_same = (b_bd is None and a_bd is None) or (
                b_bd is not None and a_bd is not None and abs(d_bd) <= attribute_tolerance
            )
            holes_same = b_rec["n_holes"] == a_rec["n_holes"]

            if frac_same and grade_same and density_same and holes_same:
                classifications.append("data_same")

        elif in_before and not in_after:
            unmatched_before_count += 1
            b_idx = b_rec["block_index"]
            a_idx = None
            b_frac = b_rec["ore_fraction"]
            a_frac = None
            d_frac = None
            b_supp_vol = b_rec["supported_volume"]
            a_supp_vol = None
            d_supp_vol = None
            b_zn = b_rec["zn_pct"]
            a_zn = None
            d_zn = None
            b_bd = b_rec["bd_meas"]
            a_bd = None
            d_bd = None

            classifications.append("unmatched_before")
            if b_zn is None:
                classifications.append("estimate_missing")

        else:  # in_after and not in_before
            unmatched_after_count += 1
            b_idx = None
            a_idx = a_rec["block_index"]
            b_frac = None
            a_frac = a_rec["ore_fraction"]
            d_frac = None
            b_supp_vol = None
            a_supp_vol = a_rec["supported_volume"]
            d_supp_vol = None
            b_zn = None
            a_zn = a_rec["zn_pct"]
            d_zn = None
            b_bd = None
            a_bd = a_rec["bd_meas"]
            d_bd = None

            classifications.append("unmatched_after")
            if a_zn is None:
                classifications.append("estimate_missing")

        # Count summary classifications
        if "new_support" in classifications:
            new_support_count += 1
        if "lost_support" in classifications:
            lost_support_count += 1
        if "support_changed" in classifications:
            support_changed_count += 1
        if "grade_changed" in classifications:
            grade_changed_count += 1
        if "estimate_missing" in classifications:
            estimate_missing_count += 1
        if "data_same" in classifications:
            data_same_count += 1
        if "density_changed" in classifications:
            density_changed_count += 1
        if "density_availability_changed" in classifications:
            density_availability_changed_count += 1
        if "support_count_changed" in classifications:
            support_count_changed_count += 1

        cells.append({
            "geometry": geometry_info,
            "before_block_index": b_idx,
            "after_block_index": a_idx,
            "before_ore_fraction": b_frac,
            "after_ore_fraction": a_frac,
            "delta_ore_fraction": d_frac,
            "before_supported_volume": b_supp_vol,
            "after_supported_volume": a_supp_vol,
            "delta_supported_volume": d_supp_vol,
            "before_zn_pct": b_zn,
            "after_zn_pct": a_zn,
            "delta_zn_pct": d_zn,
            "before_bd_meas": b_bd,
            "after_bd_meas": a_bd,
            "delta_bd_meas": d_bd,
            "before_n_holes": b_rec["n_holes"] if b_rec else None,
            "after_n_holes": a_rec["n_holes"] if a_rec else None,
            "classifications": classifications,
        })

    summary = {
        "total_before": len(before_dict),
        "total_after": len(after_dict),
        "total_cells": len(all_keys),
        "matched": matched_count,
        "unmatched_before": unmatched_before_count,
        "unmatched_after": unmatched_after_count,
        "new_support": new_support_count,
        "lost_support": lost_support_count,
        "support_changed": support_changed_count,
        "grade_changed": grade_changed_count,
        "estimate_missing": estimate_missing_count,
        "data_same": data_same_count,
        "density_changed": density_changed_count,
        "density_availability_changed": density_availability_changed_count,
        "support_count_changed": support_count_changed_count,
    }

    return {
        "summary": summary,
        "cells": cells,
    }
