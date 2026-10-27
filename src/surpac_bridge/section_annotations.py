"""Source-bound section annotations for drillholes, lithology, and assay intervals.

Provides honest geometry extraction, corridor clipping, and structured metadata
for Surpac editable vertical sections without fabricating geology, units,
density, or analytical QAQC. Drillhole traces join existing check points
by piecewise-linear segments and are explicitly labeled as check-point polylines.

Native drawing syntax is grounded in official Surpac 2020 documentation:
- Content/Surpac/scl/draw.htm (SHA 37b17c433e9a1d393ece869db0fe97f47ad3f9f0bf2d1c5dd3b7a9676dabf647)
- Content/Surpac/procedures/plotting/Autoplot.htm (SHA 5c13939ca13e26aadc270514420fb7f89d0812b01c1bc8e69171ca928a6cbb53)
"""
from __future__ import annotations

import csv
import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


OFFICIAL_SCL_DRAW_CITATION = {
    "document_id": "Content/Surpac/scl/draw.htm",
    "source_sha256": "37b17c433e9a1d393ece869db0fe97f47ad3f9f0bf2d1c5dd3b7a9676dabf647",
    "point_attributes_syntax": "ssi_method=d1,d2,...",
    "line_attributes_syntax": "ssi_method=line|d1/100/2 (world-unit text height)",
    "alignment_codes": {
        "<": "left justified",
        ">": "right justified",
        "^": "top justified",
        "v": "bottom justified",
        "*": "centre justified",
    },
    "font_syntax": "HGS_text_font=name=<font>|size=<size> <units>",
    "color_syntax": "HGS_color=text=<colour>",
}

OFFICIAL_AUTOPLOT_CITATION = {
    "document_id": "Content/Surpac/procedures/plotting/Autoplot.htm",
    "source_sha256": "5c13939ca13e26aadc270514420fb7f89d0812b01c1bc8e69171ca928a6cbb53",
    "principle": "Autoplot transfers the current Graphics display to the plotting module, retaining its drawing styles and text.",
}


def frame(start: List[float], end: List[float]) -> Tuple[Tuple[float, float], Tuple[float, float], float]:
    """Compute tangent u, normal n, and length for section baseline."""
    if len(start) != 2 or len(end) != 2 or not all(math.isfinite(float(v)) for v in (*start, *end)):
        raise ValueError("Finite XY section endpoints required")
    distance = math.hypot(end[0] - start[0], end[1] - start[1])
    if distance < 1e-6:
        raise ValueError("Section endpoints coincide")
    u = ((end[0] - start[0]) / distance, (end[1] - start[1]) / distance)
    n = (-u[1], u[0])
    return u, n, distance


def project_point(
    x: float, y: float, z: float, start: List[float], u: Tuple[float, float], n: Tuple[float, float]
) -> Tuple[float, float, float]:
    """Project 3D world coordinate to along-section distance s, lateral offset lat, and elevation z."""
    dx = x - start[0]
    dy = y - start[1]
    s = dx * u[0] + dy * u[1]
    lat = dx * n[0] + dy * n[1]
    return s, lat, z


def clip_interval_1d(a: Tuple[float, float], b: Tuple[float, float], length: float, band: float) -> Optional[Tuple[float, float]]:
    """Clip 2D line segment (s, lat) to bounding box [0, length] x [-band, band]."""
    lo, hi = 0.0, 1.0
    for index, lower, upper in ((0, 0.0, length), (1, -band, band)):
        delta = b[index] - a[index]
        if abs(delta) < 1e-12:
            if not (lower - 1e-9 <= a[index] <= upper + 1e-9):
                return None
        else:
            first, last = sorted(((lower - a[index]) / delta, (upper - a[index]) / delta))
            lo = max(lo, first)
            hi = min(hi, last)
            if hi - lo <= 1e-10:
                return None
    return lo, hi


def interpolate_trajectory_point(points: List[List[float]], depth: float, tol: float = 1e-6) -> List[float]:
    """Interpolate 3D coordinates (x, y, z) at given depth along trajectory check points.

    Strictly preserves measured support: rejects depths outside [min_depth, max_depth].
    Never silently clamps or extrapolates beyond observed stations.
    """
    if not points:
        raise ValueError("Empty trajectory points")
    min_depth = points[0][0]
    max_depth = points[-1][0]
    if depth < min_depth - tol or depth > max_depth + tol:
        raise ValueError(
            f"Depth {depth:.4f} is outside observed trajectory support [{min_depth:.4f}, {max_depth:.4f}]. "
            "Extrapolation beyond measured stations is prohibited."
        )
    if abs(depth - min_depth) <= tol:
        return [float(points[0][1]), float(points[0][2]), float(points[0][3])]
    if abs(depth - max_depth) <= tol:
        return [float(points[-1][1]), float(points[-1][2]), float(points[-1][3])]

    for i in range(len(points) - 1):
        d0 = points[i][0]
        d1 = points[i + 1][0]
        if d0 - tol <= depth <= d1 + tol:
            span = d1 - d0
            t = 0.0 if span <= 1e-12 else (depth - d0) / span
            t = max(0.0, min(1.0, t))
            return [
                points[i][j] + t * (points[i + 1][j] - points[i][j])
                for j in range(1, 4)
            ]
    raise ValueError(f"Depth {depth:.4f} could not be interpolated in trajectory segments.")


def subdivide_interval_along_trajectory(
    points: List[List[float]], from_depth: float, to_depth: float
) -> Tuple[List[Tuple[List[float], List[float]]], Optional[Tuple[float, float]], List[Tuple[float, float]]]:
    """Subdivide depth interval along existing trajectory check points into piecewise segments.

    Preserves measured support: clips interval to observed [min_depth, max_depth] stations.
    Never extrapolates or silently clamps beyond measured check points.
    Returns:
        (segments, displayed_span, unrendered_remainders)
        - segments: list of ((x1,y1,z1), (x2,y2,z2)) 3D piecewise-linear segments
        - displayed_span: (displayed_from, displayed_to) or None if interval has no support
        - unrendered_remainders: list of (rem_from, rem_to) spans outside observed support
    """
    if from_depth >= to_depth or not points:
        return [], None, []

    min_depth = points[0][0]
    max_depth = points[-1][0]

    clipped_from = max(from_depth, min_depth)
    clipped_to = min(to_depth, max_depth)

    remainders: List[Tuple[float, float]] = []
    if from_depth < min_depth:
        remainders.append((from_depth, min(to_depth, min_depth)))
    if to_depth > max_depth:
        remainders.append((max(from_depth, max_depth), to_depth))

    if clipped_to <= clipped_from:
        return [], None, remainders

    displayed_span = (clipped_from, clipped_to)

    inner_depths = [p[0] for p in points if clipped_from < p[0] < clipped_to]
    all_depths = [clipped_from] + sorted(inner_depths) + [clipped_to]
    segments = []
    for d_a, d_b in zip(all_depths, all_depths[1:]):
        if d_b - d_a > 1e-9:
            pt_a = interpolate_trajectory_point(points, d_a)
            pt_b = interpolate_trajectory_point(points, d_b)
            segments.append((pt_a, pt_b))
    return segments, displayed_span, remainders


def clip_segment_to_section(
    pt_a: List[float],
    pt_b: List[float],
    start: List[float],
    u: Tuple[float, float],
    n: Tuple[float, float],
    length: float,
    band: float,
) -> Optional[Tuple[List[float], List[float], List[float], List[float]]]:
    """Clip 3D segment to section corridor; return world and projected 2D endpoints if visible."""
    s_a, lat_a, z_a = project_point(pt_a[0], pt_a[1], pt_a[2], start, u, n)
    s_b, lat_b, z_b = project_point(pt_b[0], pt_b[1], pt_b[2], start, u, n)
    limits = clip_interval_1d((s_a, lat_a), (s_b, lat_b), length, band)
    if not limits:
        return None
    t_lo, t_hi = limits
    world_a = [pt_a[j] + t_lo * (pt_b[j] - pt_a[j]) for j in range(3)]
    world_b = [pt_a[j] + t_hi * (pt_b[j] - pt_a[j]) for j in range(3)]
    proj_s_a = s_a + t_lo * (s_b - s_a)
    proj_s_b = s_a + t_hi * (s_b - s_a)
    proj_a = [proj_s_a, world_a[2], 0.0]
    proj_b = [proj_s_b, world_b[2], 0.0]
    return world_a, world_b, proj_a, proj_b


def extract_hole_labels(
    tracks: Dict[str, List[List[float]]],
    start: List[float],
    end: List[float],
    half_width_m: float,
) -> List[Dict[str, Any]]:
    """Extract source-bound collar/top visible point labels for in-corridor drillholes.

    Does NOT label polylines as curved holes; explicitly retains 'native_check_point_polyline'.
    """
    u, n, length = frame(start, end)
    labels = []

    for hole_id, raw_points in sorted(tracks.items()):
        if not raw_points:
            continue
        points = sorted(raw_points, key=lambda p: p[0])
        collar = points[0]
        c_x, c_y, c_z = collar[1], collar[2], collar[3]
        s_col, lat_col, z_col = project_point(c_x, c_y, c_z, start, u, n)

        # Check if collar is within corridor
        collar_in_band = (0.0 <= s_col <= length) and (abs(lat_col) <= half_width_m)

        # Check if any segment of the hole intersects corridor
        hole_intersects = collar_in_band
        first_visible_proj = [s_col, z_col, 0.0] if collar_in_band else None
        first_visible_lat = lat_col

        if not collar_in_band:
            for a, b in zip(points, points[1:]):
                res = clip_segment_to_section([a[1], a[2], a[3]], [b[1], b[2], b[3]], start, u, n, length, half_width_m)
                if res:
                    hole_intersects = True
                    first_visible_proj = res[2]
                    # Calculate lateral offset at intersection
                    _, lat_entry, _ = project_point(res[0][0], res[0][1], res[0][2], start, u, n)
                    first_visible_lat = lat_entry
                    break

        if not hole_intersects or first_visible_proj is None:
            continue

        at_true_collar = abs(float(collar[0])) <= 1e-6
        label_kind = 'COLLAR_LABEL' if at_true_collar else 'FIRST_OBSERVED_CHECKPOINT_LABEL'
        if not collar_in_band:
            label_kind = 'SECTION_ENTRY_LABEL'
        labels.append({
            "hole_id": str(hole_id),
            "collar_xyz": [round(c_x, 4), round(c_y, 4), round(c_z, 4)] if at_true_collar else None,
            "source_top_check_depth_m": float(collar[0]),
            "label_kind": label_kind,
            "projected_coord": [round(first_visible_proj[0], 4), round(first_visible_proj[1], 4), 0.0],
            "lateral_offset_m": round(first_visible_lat, 4),
            "collar_in_band": collar_in_band,
            "trace_type": "native_check_point_polyline",
            "text_alignment": "^",
            "text_style": "ssi_method=line|d1<^,HGS_color=text=yellow,HGS_text_font=name=roman|size=0.18 sru",
            "d1": str(hole_id),
            "d2": label_kind,
            "d3": f"lateral={first_visible_lat:.2f}m",
        })
    return labels


def _find_file(directory: Path, candidates: List[str]) -> Optional[Path]:
    for name in candidates:
        path = directory / name
        if path.is_file():
            return path
    return None


def _visible_pieces(points, depth_from, depth_to, start, u, n, length, band):
    segments, support, remainders = subdivide_interval_along_trajectory(points, depth_from, depth_to)
    if support is None:
        return [], support, remainders
    cuts = [support[0]] + sorted(p[0] for p in points if support[0] < p[0] < support[1]) + [support[1]]
    depths = [(a, b) for a, b in zip(cuts, cuts[1:]) if b-a > 1e-9]
    result = []
    for (a, b), (pt_a, pt_b) in zip(depths, segments):
        clipped = clip_segment_to_section(pt_a, pt_b, start, u, n, length, band)
        if not clipped:
            continue
        w_a, w_b, p_a, p_b = clipped
        axis = max(range(3), key=lambda i: abs(pt_b[i]-pt_a[i]))
        delta = pt_b[axis]-pt_a[axis]
        if abs(delta) < 1e-12:
            raise ValueError('Coincident trajectory coordinates do not establish displayed depth support')
        shown_from = a + (b-a) * (w_a[axis]-pt_a[axis]) / delta
        shown_to = a + (b-a) * (w_b[axis]-pt_a[axis]) / delta
        result.append((w_a, w_b, p_a, p_b, shown_from, shown_to))
    return result, support, remainders


def extract_lithology_intervals(
    source_dir: Path,
    tracks: Dict[str, List[List[float]]],
    start: List[float],
    end: List[float],
    half_width_m: float,
    plan: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Extract honest lithology intervals clipped to section corridor.

    Returns explicit UNAVAILABLE when lithology table is absent; never infers geology from grades.
    """
    # Check plan declaration
    if plan:
        summary = plan.get("summary", {})
        if summary.get("lithology_present") is False:
            return {
                "status": "UNAVAILABLE",
                "table_present": False,
                "reason": "Explicit lithology table not provided in source model; geology cannot be inferred from grades.",
                "intervals": [],
                "intervals_count": 0,
            }

    # Only the verified model's normalized metre-depth tables may share its
    # native trajectory frame. A raw feet-depth table is not interchangeable.
    lith_file = _find_file(source_dir, ["native_lithology.csv"])
    if not lith_file:
        return {
            "status": "UNAVAILABLE",
            "table_present": False,
            "reason": "Explicit lithology table not provided in source model; geology cannot be inferred from grades.",
            "intervals": [],
            "intervals_count": 0,
        }

    u, n, length = frame(start, end)
    intervals = []
    unrendered = []

    with lith_file.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        fields = [f.strip().lower() for f in (reader.fieldnames or [])]

        # Find column mappings
        hole_col = next((f for f in (reader.fieldnames or []) if f.strip().lower() in ("hole_id", "hole", "bholeid")), None)
        from_col = next((f for f in (reader.fieldnames or []) if f.strip().lower() in ("from", "depth_from", "from_depth")), None)
        to_col = next((f for f in (reader.fieldnames or []) if f.strip().lower() in ("to", "depth_to", "to_depth")), None)
        lith_col = next((f for f in (reader.fieldnames or []) if f.strip().lower() in ("lithology", "rock", "lith", "litho")), None)

        if not (hole_col and from_col and to_col and lith_col):
            return {
                "status": "UNAVAILABLE",
                "table_present": True,
                "reason": f"Required lithology columns missing from {lith_file.name}",
                "intervals": [],
                "intervals_count": 0,
            }

        for source_row, row in enumerate(reader, 2):
            hole = row[hole_col].strip()
            if hole not in tracks:
                continue
            try:
                d_from = float(row[from_col])
                d_to = float(row[to_col])
            except (ValueError, TypeError):
                continue
            if not all(math.isfinite(d) for d in (d_from, d_to)) or d_from >= d_to:
                continue
            code = row[lith_col].strip()
            if not code:
                continue

            pts = sorted(tracks[hole], key=lambda p: p[0])
            pieces, disp_span, remainders = _visible_pieces(pts, d_from, d_to, start, u, n, length, half_width_m)
            if not disp_span:
                unrendered.append(dict(hole_id=hole, source_row=source_row, depth_from=d_from,
                                       depth_to=d_to, reason="outside_observed_trajectory_support"))
                continue
            for w_a, w_b, p_a, p_b, shown_from, shown_to in pieces:
                intervals.append({
                    "hole_id": hole,
                    "source_row": source_row,
                    "depth_from": d_from,
                    "depth_to": d_to,
                    "displayed_depth_from": round(shown_from, 4),
                    "displayed_depth_to": round(shown_to, 4),
                    "unrendered_remainders": [[round(r[0], 4), round(r[1], 4)] for r in remainders],
                    "lithology": code,
                    "world_points": [[round(v, 4) for v in w_a], [round(v, 4) for v in w_b]],
                    "projected_points": [[round(v, 4) for v in p_a], [round(v, 4) for v in p_b]],
                    "d1": hole,
                    "d2": code,
                    "d3": f"{shown_from:.2f}-{shown_to:.2f}",
                })

    return {
        "status": "PRESENT",
        "table_present": True,
        "source_file": lith_file.name,
        "reason": None,
        "intervals": intervals,
        "intervals_count": len(intervals),
        "unrendered_intervals": unrendered,
    }


def extract_assay_intervals(
    source_dir: Path,
    tracks: Dict[str, List[List[float]]],
    start: List[float],
    end: List[float],
    half_width_m: float,
    plan: Optional[Dict[str, Any]] = None,
    element: Optional[str] = None,
) -> Dict[str, Any]:
    """Extract honest assay intervals clipped to section corridor with explicit value flags and units.

    Censored and missing values are flagged honestly; unstated units remain 'source_unit (unstated)'.
    """
    assay_file = _find_file(source_dir, ["native_assay.csv"])
    if not assay_file:
        return {
            "status": "UNAVAILABLE",
            "table_present": False,
            "element": element or "UNKNOWN",
            "unit": "UNKNOWN",
            "reason": "Explicit assay table not provided in source model.",
            "intervals": [],
            "intervals_count": 0,
            "censored_count": 0,
            "missing_count": 0,
        }

    # Determine element and unit
    plan_summary = plan.get("summary", {}) if plan else {}
    element_units = plan_summary.get("element_units", {})
    if not element:
        if plan and plan.get('request', {}).get('element'):
            element = plan['request']['element']
        elif len(element_units) == 1:
            element = next(iter(element_units))
        else:
            raise ValueError('Select the source model element explicitly; no default chemical element is assumed')

    declared_unit = element_units.get(element)
    if not declared_unit or declared_unit == "source_unit":
        unit_label = "source_unit (unstated in source)"
    else:
        unit_label = declared_unit

    u, n, length = frame(start, end)
    intervals = []
    censored_count = 0
    missing_count = 0
    unrendered = []

    with assay_file.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        fn_lower = {f.strip().lower(): f for f in (reader.fieldnames or [])}

        hole_col = fn_lower.get("hole_id") or fn_lower.get("hole") or fn_lower.get("bholeid")
        from_col = fn_lower.get("depth_from") or fn_lower.get("from") or fn_lower.get("from_depth")
        to_col = fn_lower.get("depth_to") or fn_lower.get("to") or fn_lower.get("to_depth")

        if not (hole_col and from_col and to_col):
            return {
                "status": "UNAVAILABLE",
                "table_present": True,
                "element": element,
                "unit": unit_label,
                "reason": f"Required assay interval columns missing from {assay_file.name}",
                "intervals": [],
                "intervals_count": 0,
                "censored_count": 0,
                "missing_count": 0,
            }

        val_col = fn_lower.get(element.lower()) or fn_lower.get("value") or fn_lower.get("grade")
        raw_col = fn_lower.get(f"raw_{element.lower()}") or fn_lower.get("raw_value")
        flag_col = fn_lower.get(f"flag_{element.lower()}") or fn_lower.get("flag")

        for source_row, row in enumerate(reader, 2):
            hole = row[hole_col].strip()
            if hole not in tracks:
                continue
            try:
                d_from = float(row[from_col])
                d_to = float(row[to_col])
            except (ValueError, TypeError):
                continue
            if not all(math.isfinite(d) for d in (d_from, d_to)) or d_from >= d_to:
                continue

            raw_str = (row.get(raw_col) or "").strip() if raw_col else ""
            flag_str = (row.get(flag_col) or "").strip().lower() if flag_col else ""
            val_str = (row.get(val_col) or "").strip() if val_col else raw_str
            source_raw = raw_str if raw_col else val_str

            # Honest classification of assay value
            val_status = "exact"
            numeric_val: Optional[float] = None
            detection_limit: Optional[float] = None
            display_val = ""

            if (flag_str.startswith(('<', '>')) or raw_str.startswith(('<', '>'))
                    or val_str.startswith(('<', '>')) or "censored" in flag_str):
                above = any(s.startswith('>') for s in (flag_str, raw_str, val_str)) or 'above' in flag_str
                val_status = "censored_above_reporting_limit" if above else "censored_below_detection_limit"
                display_val = raw_str if raw_str.startswith(('<', '>')) else (val_str if val_str.startswith(('<', '>'))
                              else ('above reporting limit (unstated)' if above else 'below detection limit (unstated)'))
                thresh_str = raw_str.lstrip('<>') if raw_str.startswith(('<', '>')) else val_str.lstrip('<>')
                try:
                    threshold = float(thresh_str)
                    detection_limit = threshold if math.isfinite(threshold) and threshold >= 0 else None
                except ValueError:
                    detection_limit = None
                censored_count += 1
            elif flag_str == "missing" or val_str in ("-1.0", "-1", "") or (not raw_str and not val_str):
                val_status = "missing"
                numeric_val = None
                display_val = "missing"
                missing_count += 1
            else:
                try:
                    num = float(val_str)
                    if not math.isfinite(num) or num < 0:
                        val_status = "missing"
                        numeric_val = None
                        display_val = "missing"
                        missing_count += 1
                    else:
                        val_status = "exact"
                        numeric_val = num
                        display_val = f"{num:.4g}"
                except (ValueError, TypeError):
                    val_status = "missing"
                    numeric_val = None
                    display_val = "missing"
                    missing_count += 1

            pts = sorted(tracks[hole], key=lambda p: p[0])
            pieces, disp_span, remainders = _visible_pieces(pts, d_from, d_to, start, u, n, length, half_width_m)
            if not disp_span:
                unrendered.append(dict(hole_id=hole, source_row=source_row, depth_from=d_from,
                                       depth_to=d_to, raw_value=source_raw,
                                       reason="outside_observed_trajectory_support"))
                continue
            for w_a, w_b, p_a, p_b, shown_from, shown_to in pieces:
                intervals.append({
                    "hole_id": hole,
                    "source_row": source_row,
                    "depth_from": d_from,
                    "depth_to": d_to,
                    "displayed_depth_from": round(shown_from, 4),
                    "displayed_depth_to": round(shown_to, 4),
                    "unrendered_remainders": [[round(r[0], 4), round(r[1], 4)] for r in remainders],
                    "element": element,
                    "value": numeric_val,
                    "detection_limit": detection_limit,
                    "raw_value": source_raw,
                    "status": val_status,
                    "unit": unit_label,
                    "sample_id": row.get('sample_id', ''),
                    "sample_id_kind": row.get('sample_id_kind', 'NOT_PROVIDED'),
                    "original_source_line": row.get('source_line', ''),
                    "world_points": [[round(v, 4) for v in w_a], [round(v, 4) for v in w_b]],
                    "projected_points": [[round(v, 4) for v in p_a], [round(v, 4) for v in p_b]],
                    "d1": hole,
                    "d2": f"{element}:{display_val}",
                    "d3": f"{shown_from:.2f}-{shown_to:.2f}",
                })

    return {
        "status": "PRESENT",
        "table_present": True,
        "source_file": assay_file.name,
        "element": element,
        "unit": unit_label,
        "reason": None,
        "intervals": intervals,
        "intervals_count": len(intervals),
        "censored_count": censored_count,
        "missing_count": missing_count,
        "unrendered_intervals": unrendered,
    }


def build_section_annotation_manifest(
    params: Dict[str, Any],
    source_dir: Path,
    tracks: Dict[str, List[List[float]]],
    start: List[float],
    end: List[float],
    half_width_m: float,
    plan: Optional[Dict[str, Any]] = None,
    proof: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Assemble source-bound annotation manifest conforming to section-annotations/v1."""
    u, n, length = frame(start, end)
    plan_summary = plan.get("summary", {}) if plan else {}

    hole_labels = extract_hole_labels(tracks, start, end, half_width_m)
    lithology = extract_lithology_intervals(source_dir, tracks, start, end, half_width_m, plan)
    assay = extract_assay_intervals(source_dir, tracks, start, end, half_width_m, plan, params.get("element"))

    # Grounded citations
    manifest = {
        "schema": "section-annotations/v1",
        "section_id": params["section_id"],
        "run_id": params["run_id"],
        "frame": {
            "start_xy_m": [float(start[0]), float(start[1])],
            "end_xy_m": [float(end[0]), float(end[1])],
            "length_m": round(length, 4),
            "half_width_m": float(half_width_m),
            "tangent_u": [round(u[0], 6), round(u[1], 6)],
            "normal_n": [round(n[0], 6), round(n[1], 6)],
        },
        "hole_labels": hole_labels,
        "lithology": lithology,
        "assay": assay,
        "density": {
            "status": "UNAVAILABLE",
            "value": None,
            "reason": (
                "Bulk density not provided or estimated in source model; "
                "tonnage and contained metal cannot be calculated."
            ),
        },
        "qaqc": {
            "status": "UNAVAILABLE",
            "table_present": False,
            "reason": "Separate QAQC analytical quality control table absent in source archive.",
        },
        "crs": {
            "status": plan_summary.get("coordinate_conventions", {}).get("crs", "UNKNOWN"),
            "length_unit": "m",
            "vertical_datum": plan_summary.get("coordinate_conventions", {}).get("vertical_datum", "UNKNOWN"),
            "reason": "Coordinate reference system and vertical datum unstated in source data.",
        },
        "legend": {
            "sheet": "A3",
            "orientation": "Landscape",
            "coordinate_axes": "X=distance from start along section line (m); Y=elevation (m); Z=0",
            "items": [
                {
                    "label": "Model Wireframe Mesh Slice",
                    "string_id": 2,
                    "colour": "cyan",
                    "style": "solid line",
                    "description": "Triangle-plane intersection with conditional wireframe mesh.",
                },
                {
                    "label": "Drillhole Trajectory",
                    "string_id": 1,
                    "colour": "yellow",
                    "style": "polyline",
                    "description": "Piecewise-linear connection between native trajectory check points (not exact curved hole).",
                },
                {
                    "label": "Collar / Entry Labels",
                    "string_id": 3,
                    "colour": "yellow",
                    "style": "text at collar (alignment: ^)",
                    "description": "Source hole identifiers at collar or section corridor entry.",
                },
                {
                    "label": "Assay Intervals",
                    "string_id": 4,
                    "status": assay["status"],
                    "unit": assay.get("unit", "UNKNOWN"),
                    "description": "Downhole intervals with D-fields (d1=hole, d2=element:grade, d3=from-to).",
                },
                {
                    "label": "Lithological Units",
                    "string_id": 5,
                    "status": lithology["status"],
                    "description": "Downhole lithology intervals (UNAVAILABLE when explicit table absent; not inferred from grades).",
                },
            ],
            "caveats": [
                "Drillhole displays join existing native trajectory check points by straight segments; not exact curved traces or invented survey stations.",
                "Plane intersections show the chosen conditional mesh; they do not validate geology. No density, QAQC or measured structures invented.",
                "Missing lithology: explicit lithology table absent; not inferred from grades.",
                "Missing density & QAQC: not provided, no tonnage or contained metal estimated.",
                "Unstated assay units preserved as source_unit; never assumed as percentage.",
            ],
        },
        "native_text_stage": {
            "grounded_syntax": "$strings SclDraw \"style=ssi_method=line|d1<^,HGS_color=text=yellow,HGS_text_font=name=roman|size=0.18 sru\"",
            "official_help_citation": OFFICIAL_SCL_DRAW_CITATION,
            "autoplot_citation": OFFICIAL_AUTOPLOT_CITATION,
            "rendered": False,
            "stage": "PREPARED_PENDING_NATIVE_PLOT",
            "reason": (
                "The native template draws the source-bound columns, hole labels and legend using SclDraw. "
                "This manifest records preparation only. Invoke surpac_plot_deposit_section and inspect "
                "surpac_get_deposit_section for actual execution, geometry readback and native output evidence."
            ),
        },
    }
    return manifest


def build_annotation_str_rows(
    hole_labels: List[Dict[str, Any]],
    lithology_intervals: List[Dict[str, Any]],
    assay_intervals: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Build native Surpac string rows for section annotations.

    String 3: Collar label points (single point per visible hole, d1=hole_id, d2='COLLAR_LABEL', d3=lateral)
    String 4: Assay intervals (2-point segments, d1=hole_id, d2=element:val, d3=from-to)
    String 5: Lithology intervals (2-point segments, d1=hole_id, d2=lith_code, d3=from-to)
    """
    rows = []

    # String 3: Collar labels
    for idx, lbl in enumerate(hole_labels):
        coord = lbl["projected_coord"]
        rows.append({
            "string_id": 3,
            "segment_index": idx,
            "point_index": 0,
            "x": coord[0],
            "y": coord[1],
            "z": 0.0,
            "d1": lbl["d1"],
            "d2": lbl["d2"],
            "d3": lbl["d3"],
        })

    # String 4: Assay intervals
    for idx, interval in enumerate(assay_intervals):
        pts = interval["projected_points"]
        for pt_idx, pt in enumerate(pts):
            rows.append({
                "string_id": 4,
                "segment_index": idx,
                "point_index": pt_idx,
                "x": pt[0],
                "y": pt[1],
                "z": 0.0,
                "d1": interval["d1"],
                "d2": interval["d2"],
                "d3": interval["d3"],
                "d4": interval.get("unit", "UNKNOWN"),
                "d5": interval.get("status", "UNKNOWN"),
                "d6": str(interval.get("source_row", "")),
                "d7": interval.get("raw_value", ""),
                "d8": interval.get("sample_id", ""),
            })

    # String 5: Lithology intervals
    for idx, interval in enumerate(lithology_intervals):
        pts = interval["projected_points"]
        for pt_idx, pt in enumerate(pts):
            rows.append({
                "string_id": 5,
                "segment_index": idx,
                "point_index": pt_idx,
                "x": pt[0],
                "y": pt[1],
                "z": 0.0,
                "d1": interval["d1"],
                "d2": interval["d2"],
                "d3": interval["d3"],
                "d6": str(interval.get("source_row", "")),
            })

    return rows


def build_plot_annotations(manifest, section_rows):
    """Create editable display columns, text and legend without changing source XYZ.

    Offset columns are presentation geometry. All original interval coordinates,
    source rows, qualifiers and unrendered depth remainders remain in the manifest.
    Only text labels are thinned; every supported interval remains in the STR.
    """
    rows = build_annotation_str_rows(manifest['hole_labels'], manifest['lithology']['intervals'],
                                     manifest['assay']['intervals'])
    length = manifest['frame']['length_m']
    ys = [r['y'] for r in section_rows] or [0.0, 1.0]
    low, high = min(ys), max(ys)
    height = max(length / 180, (high - low) / 70, 0.5)
    offset = height * 1.1
    for row in rows:
        if row['string_id'] == 4:
            row['x'] += offset
            if row.get('d5') == 'missing':
                row['string_id'] = 11
            elif row.get('d5', '').startswith('censored'):
                row['string_id'] = 10
        elif row['string_id'] == 5:
            row['x'] -= offset

    occupied = [(label['projected_coord'][0], label['projected_coord'][0] + height * 0.7 * len(label['d1']),
                 label['projected_coord'][1] - height, label['projected_coord'][1] + height)
                for label in manifest['hole_labels']]
    shown = suppressed = 0
    for intervals, string_id, dx in ((manifest['assay']['intervals'], 8, offset),
                                      (manifest['lithology']['intervals'], 9, -offset)):
        for i, interval in enumerate(intervals):
            points = interval['projected_points']
            x = (points[0][0] + points[-1][0]) / 2 + dx
            y = (points[0][1] + points[-1][1]) / 2
            text = interval['d2']
            # Estimate text boxes in plot-world units; full editable values are
            # retained even when a short/thin interval cannot bear a legible label.
            box = (x, x + height * 0.65 * len(text), y - height * 0.7, y + height * 0.7)
            if any(box[0] < b[1] and box[1] > b[0] and box[2] < b[3] and box[3] > b[2] for b in occupied):
                suppressed += 1
                continue
            occupied.append(box)
            label_id = string_id
            if string_id == 8 and interval.get('status') == 'missing':
                label_id = 12
            elif string_id == 8 and interval.get('status', '').startswith('censored'):
                label_id = 13
            rows.append(dict(string_id=label_id, segment_index=i, point_index=0,
                             x=x, y=y, z=0.0, d1=interval['d1'], d2=text, d3=interval['d3']))
            shown += 1

    legend = [
        'SECTION: X = distance from start (m); Y = elevation (m)',
        'CYAN: conditional mesh slice | YELLOW: trajectory check-point polyline',
        'RIGHT column: ' + manifest['assay'].get('element', 'UNKNOWN') + ' | ' + manifest['assay'].get('unit', 'UNKNOWN'),
        'GREEN: exact | BLUE: censored | GREY: missing (no invented assays)',
        'LEFT column: lithology ' + manifest['lithology']['status'] + ' | MAGENTA: logged intervals',
        'Columns offset for display only; source XYZ and full intervals in annotation manifest.',
        'Dense text labels omitted: ' + str(suppressed) + '; all interval values remain in STR attributes.',
        'CRS: ' + str(manifest['crs']['status']) + ' | Density: ' + manifest['density']['status'] + ' | QAQC: ' + manifest['qaqc']['status'],
    ]
    for i, text in enumerate(legend):
        rows.append(dict(string_id=6, segment_index=i, point_index=0, x=0.0,
                         y=low - height * (4 + i * 1.8), z=0.0, d1=text))
    manifest['native_text_layout'] = dict(text_height_m=height, column_offset_m=offset,
                                         interval_labels_shown=shown, interval_labels_suppressed=suppressed,
                                         intervals_omitted_from_geometry=0, legend=legend)
    # Native SWA export groups strings numerically. Emit that same stable order,
    # with contiguous per-string segment indices, before source-bound readback.
    rows.sort(key=lambda r: (r['string_id'], r['segment_index'], r['point_index']))
    segment_maps = {}
    for row in rows:
        mapping = segment_maps.setdefault(row['string_id'], {})
        original_segment = row['segment_index']
        if original_segment not in mapping:
            mapping[original_segment] = len(mapping)
        row['segment_index'] = mapping[original_segment]
    return rows
