"""Dependency-free pure Python geometry query module for Surpac string geometry.

Provides query_geometry() for filtering, nearest-distance computation, and
pagination over normalized native String points, segments, and strings.
"""

from __future__ import annotations

import math
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple, Union

__all__ = ["query_geometry"]

_DESC_KEY_REGEX = re.compile(r"^d([1-9]|[1-9][0-9]|100)$")
_REQUIRED_ROW_KEYS = {"string_id", "segment_index", "point_index", "x", "y", "z"}


def _check_not_bool(val: Any, name: str) -> None:
    if isinstance(val, bool):
        raise TypeError(f"{name} cannot be a boolean")


def _validate_finite_number(val: Any, name: str) -> float:
    _check_not_bool(val, name)
    if not isinstance(val, (int, float)):
        raise TypeError(f"{name} must be a number, got {type(val).__name__}")
    fval = float(val)
    if not math.isfinite(fval):
        raise ValueError(f"{name} must be a finite number, got {val}")
    return fval


def _validate_int(
    val: Any,
    name: str,
    min_val: Optional[int] = None,
    max_val: Optional[int] = None,
) -> int:
    _check_not_bool(val, name)
    if not isinstance(val, int):
        raise TypeError(f"{name} must be an integer, got {type(val).__name__}")
    if min_val is not None and val < min_val:
        raise ValueError(f"{name} must be >= {min_val}, got {val}")
    if max_val is not None and val > max_val:
        raise ValueError(f"{name} must be <= {max_val}, got {val}")
    return val


def _is_desc_key(key: str) -> bool:
    return bool(_DESC_KEY_REGEX.fullmatch(str(key)))


def _dist_point_to_segment(
    px: float, py: float, pz: float,
    ax: float, ay: float, az: float,
    bx: float, by: float, bz: float,
) -> float:
    """Compute exact 3D distance between point P and line segment AB."""
    dx = bx - ax
    dy = by - ay
    dz = bz - az
    l2 = dx * dx + dy * dy + dz * dz
    if l2 <= 0.0:
        # Degenerate segment: A and B coincide
        return math.sqrt((px - ax) ** 2 + (py - ay) ** 2 + (pz - az) ** 2)
    t = ((px - ax) * dx + (py - ay) * dy + (pz - az) * dz) / l2
    if t <= 0.0:
        return math.sqrt((px - ax) ** 2 + (py - ay) ** 2 + (pz - az) ** 2)
    elif t >= 1.0:
        return math.sqrt((px - bx) ** 2 + (py - by) ** 2 + (pz - bz) ** 2)
    else:
        qx = ax + t * dx
        qy = ay + t * dy
        qz = az + t * dz
        return math.sqrt((px - qx) ** 2 + (py - qy) ** 2 + (pz - qz) ** 2)


def _dist_point_to_polyline(
    px: float, py: float, pz: float,
    pts: Sequence[Dict[str, Any]],
) -> float:
    """Compute true 3D point-to-polyline distance across all sub-segments."""
    if not pts:
        return float("inf")
    if len(pts) == 1:
        p0 = pts[0]
        return math.sqrt((px - p0["x"]) ** 2 + (py - p0["y"]) ** 2 + (pz - p0["z"]) ** 2)
    min_dist = float("inf")
    for i in range(len(pts) - 1):
        a = pts[i]
        b = pts[i + 1]
        d = _dist_point_to_segment(px, py, pz, a["x"], a["y"], a["z"], b["x"], b["y"], b["z"])
        if d < min_dist:
            min_dist = d
    return min_dist


def _bbox_overlap(
    a_min: Sequence[float], a_max: Sequence[float],
    b_min: Sequence[float], b_max: Sequence[float],
) -> bool:
    """Check inclusive 3D AABB overlap."""
    return (
        a_min[0] <= b_max[0] and a_max[0] >= b_min[0] and
        a_min[1] <= b_max[1] and a_max[1] >= b_min[1] and
        a_min[2] <= b_max[2] and a_max[2] >= b_min[2]
    )


def _point_in_bbox(
    px: float, py: float, pz: float,
    b_min: Sequence[float], b_max: Sequence[float],
) -> bool:
    """Check inclusive 3D point containment in bounding box."""
    return (
        b_min[0] <= px <= b_max[0] and
        b_min[1] <= py <= b_max[1] and
        b_min[2] <= pz <= b_max[2]
    )


def _point_matches_descriptions(
    pt_desc: Dict[str, str],
    query_desc: Dict[str, str],
) -> bool:
    """Exact literal text match for all requested description fields."""
    for k, v in query_desc.items():
        actual = pt_desc.get(k, "")
        if actual != v:
            return False
    return True


def _segment_xy_winding(points, closed):
    """Algebraic XY orientation of the complete segment, viewed from +Z.

    Subtract a local origin before summation to avoid cancellation at large
    mine-grid coordinates. This does not validate polygon simplicity or geology.
    """
    if not closed:
        return {"xy_winding": "OPEN", "signed_xy_area": None}
    origin = points[0]
    try:
        area = .5 * math.fsum(
            (a["x"] - origin["x"]) * (b["y"] - origin["y"])
            - (b["x"] - origin["x"]) * (a["y"] - origin["y"])
            for a, b in zip(points, points[1:]))
    except (OverflowError, ValueError):
        area = float("nan")
    if not math.isfinite(area):
        return {"xy_winding": "UNRESOLVED_NUMERIC_RANGE", "signed_xy_area": None}
    return {"xy_winding": "COUNTERCLOCKWISE" if area > 0 else "CLOCKWISE" if area < 0 else "DEGENERATE",
            "signed_xy_area": area}


def query_session_geometry(params, sessions):
    """Shared source-bound query after host schema validation; no MCP imports."""
    state = sessions.get(params["session_id"]).object_state(params["layer"])
    if params.get("expected_digest") is not None and state["digest"] != params["expected_digest"]:
        raise ValueError("Stale geometry digest: query the first page again before selecting or editing")
    filters = {key: value for key, value in params.items()
               if key not in {"session_id", "layer", "expected_digest"} and value is not None}
    result = query_geometry(state["geometry"], **filters)
    for item in result["items"]:
        for key in tuple(item):
            if key == "flat_index" or key.endswith("_flat_index") or key in {"bounds", "start", "end"}:
                item.pop(key)
            elif key.startswith("d") and key[1:].isdigit():
                item.pop(key)
    return dict(result, session_id=params["session_id"], layer=state["layer"], kind=params.get("kind", "point"),
        target={"session_id": params["session_id"], "layer": state["layer"], "digest": state["digest"]},
        addressing="string_id + segment_index + segment-local point_index; indices start at zero",
        coordinates="native project XYZ; units and CRS are not inferred",
        geometry_predicates={"bbox": "point containment; segment/string AABB overlap",
            "near": "3D distance to a point or the polyline, without joining separate segments",
            "descriptions": "exact literals; segment/string requires a matching vertex",
             "closed": "exactly coincident first/last XYZ; not polygon or topology validation",
             "xy_winding": "complete segment XY projection viewed from positive Z; algebraic area in project units squared, not polygon validity"},
        native_gui_selection_changed=False)


def query_geometry(
    rows: Iterable[Dict[str, Any]],
    *,
    kind: str = "point",
    string_ids: Optional[Union[int, Iterable[int]]] = None,
    segment_index: Optional[int] = None,
    bbox: Optional[Dict[str, Any]] = None,
    near: Optional[Dict[str, Any]] = None,
    descriptions: Optional[Dict[str, str]] = None,
    offset: int = 0,
    limit: int = 20,
    expect_count: Optional[int] = None,
) -> Dict[str, Any]:
    """Query normalized native String geometry rows.

    Parameters:
        rows: Iterable of dicts containing normalized String points with keys:
              string_id, segment_index, point_index, x, y, z, and optional d1..d100.
        kind: Object level to query ('point', 'segment', or 'string').
        string_ids: Integer or iterable of integers for string filtering.
        segment_index: Native segment index (>= 0).
        bbox: Inclusive bounding box {'min': [x, y, z], 'max': [x, y, z]}.
        near: Proximity filter {'position': [x, y, z], 'radius': r >= 0}.
        descriptions: Exact literal text match dict {'d1'..'d100': text}.
        offset: Pagination offset (>= 0, default 0).
        limit: Pagination limit (1..200, default 20).
        expect_count: Pre-pagination expected matched count assertion.

    Returns:
        JSON-serializable dict:
            total_objects: Total objects of requested kind before filtering.
            matched_count: Number of objects passing all filters.
            returned_count: Number of objects in current page.
            offset: Applied offset.
            has_more: Boolean indicating if further pages exist.
            next_offset: Next page offset or None.
            items: List of compact object representations.
    """
    # 1. Validate 'kind'
    if not isinstance(kind, str) or kind not in ("point", "segment", "string"):
        raise ValueError(f"Invalid kind {kind!r}. Expected 'point', 'segment', or 'string'")

    # 2. Validate 'offset' and 'limit'
    _validate_int(offset, name="offset", min_val=0)
    _validate_int(limit, name="limit", min_val=1, max_val=200)

    # 3. Validate 'expect_count'
    if expect_count is not None:
        _validate_int(expect_count, name="expect_count", min_val=0)

    # 4. Validate 'string_ids'
    target_string_ids: Optional[Set[int]] = None
    if string_ids is not None:
        _check_not_bool(string_ids, "string_ids")
        if isinstance(string_ids, int):
            if string_ids < 0:
                raise ValueError(f"string_ids must be non-negative, got {string_ids}")
            target_string_ids = {string_ids}
        elif isinstance(string_ids, (list, tuple, set, frozenset)):
            target_string_ids = set()
            for sid in string_ids:
                _check_not_bool(sid, "string_id")
                if not isinstance(sid, int):
                    raise TypeError(f"Each string_id must be an integer, got {type(sid).__name__}")
                if sid < 0:
                    raise ValueError(f"string_id must be non-negative, got {sid}")
                target_string_ids.add(sid)
        elif isinstance(string_ids, Iterable) and not isinstance(string_ids, (str, bytes, dict)):
            target_string_ids = set()
            for sid in string_ids:
                _check_not_bool(sid, "string_id")
                if not isinstance(sid, int):
                    raise TypeError(f"Each string_id must be an integer, got {type(sid).__name__}")
                if sid < 0:
                    raise ValueError(f"string_id must be non-negative, got {sid}")
                target_string_ids.add(sid)
        else:
            raise TypeError(
                f"string_ids must be an integer or iterable of integers, got {type(string_ids).__name__}"
            )

    # 5. Validate 'segment_index'
    if segment_index is not None:
        _validate_int(segment_index, name="segment_index", min_val=0)

    # 6. Validate 'bbox'
    bbox_min: Optional[List[float]] = None
    bbox_max: Optional[List[float]] = None
    if bbox is not None:
        if not isinstance(bbox, dict):
            raise TypeError(f"bbox must be a dictionary, got {type(bbox).__name__}")
        unknown_bbox_keys = set(bbox.keys()) - {"min", "max"}
        if unknown_bbox_keys:
            raise ValueError(f"bbox contains unknown fields: {sorted(unknown_bbox_keys)}")
        if "min" not in bbox or "max" not in bbox:
            raise ValueError("bbox must contain both 'min' and 'max'")
        min_raw = bbox["min"]
        max_raw = bbox["max"]
        if not isinstance(min_raw, (list, tuple)) or len(min_raw) != 3:
            raise ValueError("bbox['min'] must be a 3-element list/tuple [x, y, z]")
        if not isinstance(max_raw, (list, tuple)) or len(max_raw) != 3:
            raise ValueError("bbox['max'] must be a 3-element list/tuple [x, y, z]")
        bbox_min = [_validate_finite_number(c, f"bbox['min'][{i}]") for i, c in enumerate(min_raw)]
        bbox_max = [_validate_finite_number(c, f"bbox['max'][{i}]") for i, c in enumerate(max_raw)]
        for i, axis in enumerate(("x", "y", "z")):
            if bbox_min[i] > bbox_max[i]:
                raise ValueError(
                    f"Inverted bbox on {axis} axis: min ({bbox_min[i]}) exceeds max ({bbox_max[i]})"
                )

    # 7. Validate 'near'
    near_pos: Optional[List[float]] = None
    near_radius: Optional[float] = None
    if near is not None:
        if not isinstance(near, dict):
            raise TypeError(f"near must be a dictionary, got {type(near).__name__}")
        unknown_near_keys = set(near.keys()) - {"position", "radius"}
        if unknown_near_keys:
            raise ValueError(f"near contains unknown fields: {sorted(unknown_near_keys)}")
        if "position" not in near or "radius" not in near:
            raise ValueError("near must contain both 'position' and 'radius'")
        pos_raw = near["position"]
        if not isinstance(pos_raw, (list, tuple)) or len(pos_raw) != 3:
            raise ValueError("near['position'] must be a 3-element list/tuple [x, y, z]")
        near_pos = [_validate_finite_number(c, f"near['position'][{i}]") for i, c in enumerate(pos_raw)]
        near_radius = _validate_finite_number(near["radius"], "near['radius']")
        if near_radius < 0.0:
            raise ValueError(f"near['radius'] must be non-negative, got {near_radius}")

    # 8. Validate 'descriptions'
    clean_desc: Optional[Dict[str, str]] = None
    if descriptions is not None:
        if not isinstance(descriptions, dict):
            raise TypeError(f"descriptions must be a dictionary, got {type(descriptions).__name__}")
        clean_desc = {}
        for k, v in descriptions.items():
            if not _is_desc_key(str(k)):
                raise ValueError(f"Invalid description field {k!r}: allowed fields are d1..d100")
            _check_not_bool(v, f"descriptions[{k!r}]")
            if not isinstance(v, str):
                raise TypeError(f"descriptions[{k!r}] value must be a string, got {type(v).__name__}")
            clean_desc[str(k)] = v

    # 9. Validate and ingest 'rows'
    if rows is None or not isinstance(rows, Iterable):
        raise TypeError(f"rows must be an iterable of dictionaries, got {type(rows).__name__}")

    normalized_points: List[Dict[str, Any]] = []
    seen_addresses: Set[Tuple[int, int, int]] = set()

    for flat_index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise TypeError(f"Each row must be a dictionary, got {type(row).__name__} at index {flat_index}")

        # Refuse unknown fields at declared interface
        for k in row:
            if k not in _REQUIRED_ROW_KEYS and not _is_desc_key(str(k)):
                raise ValueError(f"Unknown field in row at index {flat_index}: {k!r}")

        missing_keys = _REQUIRED_ROW_KEYS - row.keys()
        if missing_keys:
            raise ValueError(f"Missing required fields in row at index {flat_index}: {sorted(missing_keys)}")

        sid = _validate_int(row["string_id"], f"row[{flat_index}]['string_id']", min_val=0)
        seg_idx = _validate_int(row["segment_index"], f"row[{flat_index}]['segment_index']", min_val=0)
        pt_idx = _validate_int(row["point_index"], f"row[{flat_index}]['point_index']", min_val=0)

        address = (sid, seg_idx, pt_idx)
        if address in seen_addresses:
            raise ValueError(
                f"Duplicate native point address at index {flat_index}: "
                f"string_id={sid}, segment_index={seg_idx}, point_index={pt_idx}"
            )
        seen_addresses.add(address)

        x = _validate_finite_number(row["x"], f"row[{flat_index}]['x']")
        y = _validate_finite_number(row["y"], f"row[{flat_index}]['y']")
        z = _validate_finite_number(row["z"], f"row[{flat_index}]['z']")

        # Ingest descriptions, preserving empty descriptions
        desc_dict: Dict[str, str] = {}
        for k, v in row.items():
            if _is_desc_key(str(k)):
                _check_not_bool(v, f"row[{flat_index}][{k!r}]")
                if v is not None and not isinstance(v, str):
                    raise TypeError(f"Description field {k!r} must be a string or None, got {type(v).__name__}")
                desc_dict[str(k)] = "" if v is None else str(v)

        normalized_points.append({
            "string_id": sid,
            "segment_index": seg_idx,
            "point_index": pt_idx,
            "flat_index": flat_index,
            "x": x,
            "y": y,
            "z": z,
            "descriptions": desc_dict,
        })

    # 10. Group points into segments and strings (preserving native traversal order)
    segments_map: Dict[Tuple[int, int], List[Dict[str, Any]]] = {}
    segment_order: List[Tuple[int, int]] = []
    strings_map: Dict[int, List[Dict[str, Any]]] = {}
    string_order: List[int] = []

    for pt in normalized_points:
        seg_key = (pt["string_id"], pt["segment_index"])
        if seg_key not in segments_map:
            segments_map[seg_key] = []
            segment_order.append(seg_key)
        segments_map[seg_key].append(pt)

        s_id = pt["string_id"]
        if s_id not in strings_map:
            strings_map[s_id] = []
            string_order.append(s_id)
        strings_map[s_id].append(pt)

    # 11. Process objects by 'kind'
    matched_items: List[Dict[str, Any]] = []

    if kind == "point":
        total_objects = len(normalized_points)
        for pt in normalized_points:
            if target_string_ids is not None and pt["string_id"] not in target_string_ids:
                continue
            if segment_index is not None and pt["segment_index"] != segment_index:
                continue
            if bbox_min is not None and bbox_max is not None:
                if not _point_in_bbox(pt["x"], pt["y"], pt["z"], bbox_min, bbox_max):
                    continue
            dist: Optional[float] = None
            if near_pos is not None and near_radius is not None:
                dist = math.sqrt(
                    (pt["x"] - near_pos[0]) ** 2 +
                    (pt["y"] - near_pos[1]) ** 2 +
                    (pt["z"] - near_pos[2]) ** 2
                )
                if dist > near_radius:
                    continue
            if clean_desc is not None:
                if not _point_matches_descriptions(pt["descriptions"], clean_desc):
                    continue

            item: Dict[str, Any] = {
                "string_id": pt["string_id"],
                "segment_index": pt["segment_index"],
                "point_index": pt["point_index"],
                "flat_index": pt["flat_index"],
                "x": pt["x"],
                "y": pt["y"],
                "z": pt["z"],
                "descriptions": dict(pt["descriptions"]),
                "_traversal_index": pt["flat_index"],
            }
            for dk, dv in pt["descriptions"].items():
                item[dk] = dv
            if dist is not None:
                item["distance"] = dist
            matched_items.append(item)

    elif kind == "segment":
        total_objects = len(segment_order)
        for seg_key in segment_order:
            sid, s_idx = seg_key
            pts = segments_map[seg_key]

            if target_string_ids is not None and sid not in target_string_ids:
                continue
            if segment_index is not None and s_idx != segment_index:
                continue

            seg_min = [min(p["x"] for p in pts), min(p["y"] for p in pts), min(p["z"] for p in pts)]
            seg_max = [max(p["x"] for p in pts), max(p["y"] for p in pts), max(p["z"] for p in pts)]

            if bbox_min is not None and bbox_max is not None:
                if not _bbox_overlap(seg_min, seg_max, bbox_min, bbox_max):
                    continue

            dist = None
            if near_pos is not None and near_radius is not None:
                dist = _dist_point_to_polyline(near_pos[0], near_pos[1], near_pos[2], pts)
                if dist > near_radius:
                    continue

            if clean_desc is not None:
                # ANY-vertex semantics for segments
                if not any(_point_matches_descriptions(p["descriptions"], clean_desc) for p in pts):
                    continue

            p0 = pts[0]
            p_end = pts[-1]
            is_closed = (len(pts) >= 2 and all(p0[axis] == p_end[axis] for axis in ("x", "y", "z")))

            item = {
                "string_id": sid,
                "segment_index": s_idx,
                "point_count": len(pts),
                "closed": is_closed,
                **_segment_xy_winding(pts, is_closed),
                "xy_projection_horizontal": seg_min[2] == seg_max[2],
                "endpoints": {
                    "start": [p0["x"], p0["y"], p0["z"]],
                    "end": [p_end["x"], p_end["y"], p_end["z"]],
                },
                "start": [p0["x"], p0["y"], p0["z"]],
                "end": [p_end["x"], p_end["y"], p_end["z"]],
                "start_point_index": p0["point_index"],
                "end_point_index": p_end["point_index"],
                "start_flat_index": p0["flat_index"],
                "end_flat_index": p_end["flat_index"],
                "bbox": {
                    "min": seg_min,
                    "max": seg_max,
                },
                "bounds": {
                    "min": seg_min,
                    "max": seg_max,
                },
                "_traversal_index": p0["flat_index"],
            }
            if dist is not None:
                item["distance"] = dist
            matched_items.append(item)

    elif kind == "string":
        total_objects = len(string_order)
        for s_id in string_order:
            str_pts = strings_map[s_id]
            str_segs = [segments_map[k] for k in segment_order if k[0] == s_id]

            if target_string_ids is not None and s_id not in target_string_ids:
                continue
            if segment_index is not None and (s_id, segment_index) not in segments_map:
                continue

            str_min = [min(p["x"] for p in str_pts), min(p["y"] for p in str_pts), min(p["z"] for p in str_pts)]
            str_max = [max(p["x"] for p in str_pts), max(p["y"] for p in str_pts), max(p["z"] for p in str_pts)]

            if bbox_min is not None and bbox_max is not None:
                if not _bbox_overlap(str_min, str_max, bbox_min, bbox_max):
                    continue

            dist = None
            if near_pos is not None and near_radius is not None:
                dist = min(
                    _dist_point_to_polyline(near_pos[0], near_pos[1], near_pos[2], seg_pts)
                    for seg_pts in str_segs
                )
                if dist > near_radius:
                    continue

            if clean_desc is not None:
                # ANY-vertex semantics for strings
                if not any(_point_matches_descriptions(p["descriptions"], clean_desc) for p in str_pts):
                    continue

            item = {
                "string_id": s_id,
                "segment_count": len(str_segs),
                "point_count": len(str_pts),
                "bbox": {
                    "min": str_min,
                    "max": str_max,
                },
                "bounds": {
                    "min": str_min,
                    "max": str_max,
                },
                "_traversal_index": str_pts[0]["flat_index"],
            }
            if dist is not None:
                item["distance"] = dist
            matched_items.append(item)

    # 12. Evaluate 'expect_count' assertion on full filtered count before pagination
    matched_count = len(matched_items)
    if expect_count is not None:
        if matched_count != expect_count:
            raise ValueError(
                f"Filtered object count mismatch: expected {expect_count}, "
                f"but matched {matched_count} objects of kind {kind!r}"
            )

    # 13. Stable deterministic ordering: distance ascending, then native traversal order
    if near_pos is not None:
        matched_items.sort(key=lambda x: (x["distance"], x["_traversal_index"]))
    else:
        matched_items.sort(key=lambda x: x["_traversal_index"])

    # 14. Pagination slicing
    page_items = matched_items[offset : offset + limit]
    returned_count = len(page_items)
    has_more = (offset + returned_count) < matched_count
    next_offset = (offset + returned_count) if has_more else None

    # 15. Strip internal tracking fields
    for it in page_items:
        it.pop("_traversal_index", None)

    return {
        "total_objects": total_objects,
        "matched_count": matched_count,
        "returned_count": returned_count,
        "offset": offset,
        "has_more": has_more,
        "next_offset": next_offset,
        "items": page_items,
    }

