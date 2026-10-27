"""Pure Python 3D ray-to-triangle mesh query module for Surpac Agent.

Provides trace_ray_triangles() for ray-mesh intersection queries over
native Surpac DTM exported triangle rows.

Features:
- Standard-library only, zero external dependencies
- Two-sided triangle intersections (front-face and back-face)
- Preservation of edge and vertex ties without arbitrary identity selection
- Rejection of zero direction, invalid types, booleans, non-finite floats,
  invalid limits, and malformed rows
- Scale-invariant detection of degenerate (zero-area) and parallel triangles
- Direction vector normalization preserving physical Euclidean distance in input CRS
- Numeric stability for large project-coordinate offsets (Surpac mining coordinates)
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from typing import Any, Dict, List, Optional, Tuple

__all__ = ["trace_ray_triangles"]

_BARYCENTRIC_EPSILON = 1e-9
_PARALLEL_COS_EPSILON = 1e-12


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


def trace_ray_triangles(
    rows: Iterable[Sequence[Any]],
    origin: Sequence[Any],
    direction: Sequence[Any],
    *,
    max_distance: Optional[float] = None,
    max_hits: int = 20,
) -> Dict[str, Any]:
    """Trace a 3D ray against a collection of triangles and return all hits.

    Parameters:
        rows: Iterable of triangle row sequences. Each row must contain exactly
            12 elements: (object_id, trisolation_id, triangle_id, x0, y0, z0,
            x1, y1, z1, x2, y2, z2).
        origin: 3D point (ox, oy, oz) marking the ray start position.
        direction: 3D vector (dx, dy, dz) defining the ray pointing direction.
            Will be normalized internally so distances represent true Euclidean
            units in the coordinate system of the input triangles.
        max_distance: Optional non-negative maximum physical distance threshold.
        max_hits: Maximum number of closest hits to return (default 20, >= 1).

    Returns:
        Dictionary containing:
            - total_hits: total hits found before max_hits truncation
            - matched_count: alias for total_hits
            - returned_count: number of hits returned in this result
            - total_triangles: total number of valid triangles examined
            - hits: list of hit dictionaries sorted by distance ascending, each
              containing identity, object_id, trisolation_id, triangle_id,
              distance, hit_xyz, point, barycentric (w0, w1, w2), u, v, w
            - items: alias for hits
    """
    # 1. Validate max_hits
    max_hits = _validate_int(max_hits, "max_hits", min_val=1)

    # 2. Validate max_distance
    if max_distance is not None:
        max_distance = _validate_finite_number(max_distance, "max_distance")
        if max_distance < 0.0:
            raise ValueError(f"max_distance must be >= 0, got {max_distance}")

    # 3. Validate origin
    if not isinstance(origin, Sequence) or isinstance(origin, (str, bytes)):
        raise TypeError("origin must be a sequence of 3 numbers")
    if len(origin) != 3:
        raise ValueError(f"origin must have exactly 3 coordinates, got {len(origin)}")
    ox = _validate_finite_number(origin[0], "origin[0]")
    oy = _validate_finite_number(origin[1], "origin[1]")
    oz = _validate_finite_number(origin[2], "origin[2]")

    # 4. Validate direction
    if not isinstance(direction, Sequence) or isinstance(direction, (str, bytes)):
        raise TypeError("direction must be a sequence of 3 numbers")
    if len(direction) != 3:
        raise ValueError(f"direction must have exactly 3 coordinates, got {len(direction)}")
    dx = _validate_finite_number(direction[0], "direction[0]")
    dy = _validate_finite_number(direction[1], "direction[1]")
    dz = _validate_finite_number(direction[2], "direction[2]")

    direction_scale = max(abs(dx), abs(dy), abs(dz))
    if direction_scale == 0.0:
        raise ValueError("direction cannot be zero vector")
    scaled = (dx / direction_scale, dy / direction_scale, dz / direction_scale)
    dir_len = math.hypot(*scaled)
    ndx, ndy, ndz = (value / dir_len for value in scaled)

    # 5. Validate rows iterable
    if not isinstance(rows, Iterable) or isinstance(rows, (str, bytes)):
        raise TypeError(f"rows must be an iterable of sequences, got {type(rows).__name__}")

    all_hits: List[Dict[str, Any]] = []
    total_triangles = 0

    # 6. Process each triangle row
    for row_idx, row in enumerate(rows):
        if not isinstance(row, Sequence) or isinstance(row, (str, bytes)):
            raise TypeError(f"row at index {row_idx} must be a sequence, got {type(row).__name__}")
        if len(row) != 12:
            raise ValueError(f"row at index {row_idx} must have 12 elements, got {len(row)}")

        obj_id = _validate_int(row[0], f"rows[{row_idx}].object_id")
        triso_id = _validate_int(row[1], f"rows[{row_idx}].trisolation_id")
        tri_id = _validate_int(row[2], f"rows[{row_idx}].triangle_id")

        x0 = _validate_finite_number(row[3], f"rows[{row_idx}].x0")
        y0 = _validate_finite_number(row[4], f"rows[{row_idx}].y0")
        z0 = _validate_finite_number(row[5], f"rows[{row_idx}].z0")
        x1 = _validate_finite_number(row[6], f"rows[{row_idx}].x1")
        y1 = _validate_finite_number(row[7], f"rows[{row_idx}].y1")
        z1 = _validate_finite_number(row[8], f"rows[{row_idx}].z1")
        x2 = _validate_finite_number(row[9], f"rows[{row_idx}].x2")
        y2 = _validate_finite_number(row[10], f"rows[{row_idx}].y2")
        z2 = _validate_finite_number(row[11], f"rows[{row_idx}].z2")

        total_triangles += 1

        # Edge vectors
        e1x = x1 - x0
        e1y = y1 - y0
        e1z = z1 - z0

        e2x = x2 - x0
        e2y = y2 - y0
        e2z = z2 - z0

        # Normal vector N = E1 x E2
        nx = e1y * e2z - e1z * e2y
        ny = e1z * e2x - e1x * e2z
        nz = e1x * e2y - e1y * e2x

        n_len = math.hypot(nx, ny, nz)
        if not math.isfinite(n_len):
            raise ValueError("Triangle arithmetic exceeds the finite numeric range")
        if n_len == 0.0:
            # Degenerate triangle (zero area / collinear or coincident vertices)
            continue

        # Vector P = D x E2
        px = ndy * e2z - ndz * e2y
        py = ndz * e2x - ndx * e2z
        pz = ndx * e2y - ndy * e2x

        # Möller-Trumbore determinant: det = E1 . (D x E2) = E1 . P
        det = e1x * px + e1y * py + e1z * pz

        # Check parallel / coplanar: |N . D| / |N| is the sine of angle with triangle plane
        if not math.isfinite(det):
            raise ValueError("Triangle determinant exceeds the finite numeric range")
        if det == 0.0 or abs(det) <= _PARALLEL_COS_EPSILON * n_len:
            continue

        inv_det = 1.0 / det
        if not math.isfinite(inv_det):
            raise ValueError("Triangle determinant is below the finite numeric range")

        # Vector T = Origin - V0
        tx = ox - x0
        ty = oy - y0
        tz = oz - z0

        # Barycentric coordinate v1 (weight of vertex 1)
        v1 = (tx * px + ty * py + tz * pz) * inv_det
        if not math.isfinite(v1):
            raise ValueError("Ray intersection barycentric coordinate is not finite")
        if v1 < -_BARYCENTRIC_EPSILON or v1 > 1.0 + _BARYCENTRIC_EPSILON:
            continue

        # Vector Q = T x E1
        qx = ty * e1z - tz * e1y
        qy = tz * e1x - tx * e1z
        qz = tx * e1y - ty * e1x

        # Barycentric coordinate v2 (weight of vertex 2)
        v2 = (ndx * qx + ndy * qy + ndz * qz) * inv_det
        if not math.isfinite(v2):
            raise ValueError("Ray intersection barycentric coordinate is not finite")
        if v2 < -_BARYCENTRIC_EPSILON or (v1 + v2) > 1.0 + _BARYCENTRIC_EPSILON:
            continue

        # Ray distance parameter t
        t = (e2x * qx + e2y * qy + e2z * qz) * inv_det

        # Distance must be non-negative (ray travels forward)
        if not math.isfinite(t):
            raise ValueError("Ray intersection distance is not finite")
        if t < 0.0:
            continue

        # max_distance filter
        if max_distance is not None and t > max_distance:
            continue

        # Normalized barycentric weights: (w0, w1, w2) for V0, V1, V2
        w0 = 1.0 - v1 - v2
        w1 = v1
        w2 = v2

        # Clamp boundary numerical noise to [0.0, 1.0] and re-normalize sum to 1.0
        cw0 = max(0.0, min(1.0, w0))
        cw1 = max(0.0, min(1.0, w1))
        cw2 = max(0.0, min(1.0, w2))
        w_sum = cw0 + cw1 + cw2
        if w_sum > 0.0:
            norm_w0 = cw0 / w_sum
            norm_w1 = cw1 / w_sum
            norm_w2 = cw2 / w_sum
        else:
            norm_w0, norm_w1, norm_w2 = 1.0 / 3.0, 1.0 / 3.0, 1.0 / 3.0

        # Physical hit point in 3D space
        hx = ox + t * ndx
        hy = oy + t * ndy
        hz = oz + t * ndz
        if not all(math.isfinite(value) for value in (hx, hy, hz)):
            raise ValueError("Ray intersection position is not finite")

        hit: Dict[str, Any] = {
            "identity": (obj_id, triso_id, tri_id),
            "object_id": obj_id,
            "trisolation_id": triso_id,
            "triangle_id": tri_id,
            "distance": t,
            "hit_xyz": (hx, hy, hz),
            "point": (hx, hy, hz),
            "barycentric": (norm_w0, norm_w1, norm_w2),
            "u": norm_w0,
            "v": norm_w1,
            "w": norm_w2,
            "_row_index": row_idx,
        }
        all_hits.append(hit)

    # 7. Sort all matched hits by distance ascending, then deterministic tie-breaking
    all_hits.sort(
        key=lambda h: (
            h["distance"],
            h["object_id"],
            h["trisolation_id"],
            h["triangle_id"],
            h["_row_index"],
        )
    )

    total_hits = len(all_hits)
    truncated = total_hits > max_hits
    cutoff_tie = truncated and math.isclose(all_hits[max_hits - 1]["distance"],
                                             all_hits[max_hits]["distance"],
                                             rel_tol=1e-12, abs_tol=1e-12)

    # 8. Truncate to max_hits and remove internal tracking fields
    page_hits = all_hits[:max_hits]
    for h in page_hits:
        h.pop("_row_index", None)

    return {
        "total_hits": total_hits,
        "matched_count": total_hits,
        "returned_count": len(page_hits),
        "truncated": truncated,
        "cutoff_distance_tie": cutoff_tie,
        "total_triangles": total_triangles,
        "hits": page_hits,
        "items": page_hits,
    }
