"""Bounded two-TIN lower/upper envelope computation over intersection footprint.

Implements pure computational envelope following CGAL 3D envelope definitions and
Shapely 2.1.2 planar arrangement overlay. Evaluates exact source-triangle planes
without rasterization, GEOS Z-interpolation, or extrapolation past input footprints.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

from shapely import STRtree, get_coordinates, intersection, node, union_all
from shapely.geometry import LineString, MultiLineString, Polygon
from shapely.ops import polygonize, split


def _get_plane_coefficients(tri: np.ndarray) -> tuple[float, float, float]:
    """Compute plane equation z = sx * x + sy * y + c from 3D triangle vertices."""
    p0, p1, p2 = tri[0], tri[1], tri[2]
    v1 = p1 - p0
    v2 = p2 - p0
    n = np.cross(v1, v2)
    if abs(n[2]) < 1e-14:
        raise ValueError("Vertical triangle detected during plane solving")
    sx = float(-n[0] / n[2])
    sy = float(-n[1] / n[2])
    c = float(p0[2] - sx * p0[0] - sy * p0[1])
    if not (math.isfinite(sx) and math.isfinite(sy) and math.isfinite(c)):
        raise ValueError("Non-finite plane coefficients computed")
    return sx, sy, c


def _validate_tin(
    arr: np.ndarray,
    name: str,
    tolerance_m: float,
    candidate_budget: int,
) -> list[Polygon]:
    """Validate TIN: finite, non-degenerate, XY-monotone, consistent shared heights."""
    if len(arr) == 0:
        return []

    polys: list[Polygon] = []
    planes: list[tuple[float, float, float]] = []

    for idx, tri in enumerate(arr):
        p0, p1, p2 = tri[0], tri[1], tri[2]
        cross_2d = (p1[0] - p0[0]) * (p2[1] - p0[1]) - (p1[1] - p0[1]) * (p2[0] - p0[0])
        area_2d = 0.5 * abs(cross_2d)
        if area_2d <= tolerance_m**2:
            raise ValueError(
                f"{name} triangle {idx} is vertical or degenerate in 2D projection "
                f"(2D area {area_2d} <= tolerance {tolerance_m})"
            )

        planes.append(_get_plane_coefficients(tri))
        poly = Polygon(tri[:, :2])
        polys.append(poly)

    # Check for self-overlapping faces (XY-monotone) and consistent shared heights
    if len(polys) > 1:
        tree = STRtree(polys)
        count = 0
        for i, poly in enumerate(polys):
          candidates = tree.query(poly, predicate="intersects")
          count += len(candidates)
          if count > candidate_budget:
            raise ValueError(f"{name} validation candidate work budget exceeded")
          for j in candidates:
            if i < j:
                inter = intersection(polys[i], polys[j], grid_size=0)
                if inter.is_empty:
                    continue
                if inter.area > tolerance_m**2:
                    raise ValueError(
                        f"{name} has self-overlapping faces ({i} and {j}) in 2D projection "
                        f"(overlap area {inter.area} > tolerance {tolerance_m}; violates XY-monotone requirement)"
                    )
                # Check consistent heights along shared boundary (shared edge or vertex)
                for pt in get_coordinates(inter):
                    zi = planes[i][0] * pt[0] + planes[i][1] * pt[1] + planes[i][2]
                    zj = planes[j][0] * pt[0] + planes[j][1] * pt[1] + planes[j][2]
                    if abs(zi - zj) > tolerance_m:
                        raise ValueError(
                            f"{name} has inconsistent heights along shared boundary between "
                            f"triangles {i} and {j} at ({pt[0]}, {pt[1]}): {zi} vs {zj}"
                        )

    return polys


def compute_envelope(
    triangles_a: Any,
    triangles_b: Any,
    *,
    operation: str = "lower",
    tolerance_m: float = 1e-8,
    max_output_triangles: int = 20000,
) -> dict[str, Any]:
    """Compute the lower or upper envelope of two TIN surfaces over their intersection footprint.

    Parameters
    ----------
    triangles_a : array-like of shape (N, 3, 3)
        Input TIN surface A vertices in local metres (XYZ).
    triangles_b : array-like of shape (M, 3, 3)
        Input TIN surface B vertices in local metres (XYZ).
    operation : {'lower', 'upper'}, default 'lower'
        Whether to compute the lower envelope (pointwise minimum height) or
        upper envelope (pointwise maximum height).
    tolerance_m : float, default 1e-8
        Numerical tolerance in metres for geometric checks and merging.
    max_output_triangles : int, default 20000
        Maximum permitted output triangles before raising a budget error.

    Returns
    -------
    dict
        JSON-serializable result containing:
        - 'triangles': list of [ [x, y, z], [x, y, z], [x, y, z] ] (all CCW in 2D)
        - 'contributors': list of {'source': 'a' | 'b', 'triangle_index': int}
        - 'checks': dictionary of execution metrics and validation flags
        - 'coverage': 'intersection'
    """
    if operation not in ("lower", "upper"):
        raise ValueError(f"Invalid operation '{operation}'; must be 'lower' or 'upper'")
    if tolerance_m <= 0 or not math.isfinite(tolerance_m):
        raise ValueError("tolerance_m must be a positive finite number")
    if type(max_output_triangles) is not int or max_output_triangles <= 0:
        raise ValueError("max_output_triangles must be a positive integer")

    # Ensure source arrays are immutable and convert safely
    arr_a = np.array(triangles_a, dtype=float, copy=True)
    arr_b = np.array(triangles_b, dtype=float, copy=True)
    if arr_a.size == 0:
        arr_a = arr_a.reshape((0, 3, 3))
    if arr_b.size == 0:
        arr_b = arr_b.reshape((0, 3, 3))

    for name, arr in [("triangles_a", arr_a), ("triangles_b", arr_b)]:
        if not np.isfinite(arr).all():
            raise ValueError(f"{name} contains non-finite (NaN or Inf) values")
        if arr.ndim != 3 or arr.shape[1] != 3 or arr.shape[2] != 3:
            raise ValueError(f"{name} must have shape (N, 3, 3)")

    # Validate after translating into a local XY frame. This also avoids
    # cancellation when comparing source heights at a large UTM origin.
    nonempty = [arr for arr in (arr_a, arr_b) if len(arr)]
    min_x = float(min(arr[:, :, 0].min() for arr in nonempty)) if nonempty else 0.0
    min_y = float(min(arr[:, :, 1].min() for arr in nonempty)) if nonempty else 0.0
    local_a, local_b = arr_a.copy(), arr_b.copy()
    for local in (local_a, local_b):
        local[:, :, 0] -= min_x
        local[:, :, 1] -= min_y
    validation_budget = max(100000, max_output_triangles * 16)
    _validate_tin(local_a, "triangles_a", tolerance_m, validation_budget)
    _validate_tin(local_b, "triangles_b", tolerance_m, validation_budget)

    if len(arr_a) == 0 or len(arr_b) == 0:
        return {
            "triangles": [],
            "contributors": [],
            "checks": {
                "empty": True,
                "max_adjustment": 0.0,
                "input_triangles_a": int(len(arr_a)),
                "input_triangles_b": int(len(arr_b)),
                "output_triangles": 0,
            },
            "coverage": "intersection",
        }

    planes_a = [_get_plane_coefficients(t) for t in local_a]
    planes_b = [_get_plane_coefficients(t) for t in local_b]

    local_polys_a = [Polygon(t[:, :2]) for t in local_a]
    local_polys_b = [Polygon(t[:, :2]) for t in local_b]
    # GEOS may return floating-point sliver cells far below the attainable
    # area precision of this XY frame. This is an area bound, not metres.
    xy_scale = max(float(local_a[:, :, :2].max()), float(local_b[:, :, :2].max()), 1.0)
    area_epsilon = max(tolerance_m**2, 64 * np.finfo(float).eps * xy_scale**2)

    tree_b = STRtree(local_polys_b)

    pieces: list[tuple[Polygon, str, int]] = []
    candidate_budget = max(max_output_triangles * 5, 50000)
    total_candidates = 0

    for i, pa in enumerate(local_polys_a):
        candidates = tree_b.query(pa, predicate="intersects")
        total_candidates += len(candidates)
        if total_candidates > candidate_budget:
            raise ValueError(
                f"Candidate pair work budget ({candidate_budget}) exceeded "
                f"during triangle pairing (count {total_candidates})"
            )
        for j in sorted(candidates):
            pb = local_polys_b[j]
            inter = intersection(pa, pb, grid_size=0)
            if inter.is_empty or inter.area <= area_epsilon:
                continue

            sa_x, sa_y, ca = planes_a[i]
            sb_x, sb_y, cb = planes_b[j]
            ds_x = sa_x - sb_x
            ds_y = sa_y - sb_y
            dc = ca - cb

            geoms = (
                [inter]
                if isinstance(inter, Polygon)
                else [g for g in inter.geoms if isinstance(g, Polygon) and g.area > area_epsilon]
            )

            for g in geoms:
                coords = list(g.exterior.coords)[:-1]
                hs = [ds_x * x + ds_y * y + dc for x, y in coords]
                min_h, max_h = min(hs), max(hs)

                sub_polys: list[Polygon] = []
                grad_norm_sq = ds_x**2 + ds_y**2
                if min_h < -tolerance_m and max_h > tolerance_m and grad_norm_sq > 1e-20:
                    minx, miny, maxx, maxy = g.bounds
                    diag = float(np.hypot(maxx - minx, maxy - miny)) + 1.0
                    cx, cy = (minx + maxx) / 2.0, (miny + maxy) / 2.0

                    line_dir = np.array([-ds_y, ds_x])
                    line_dir = line_dir / np.linalg.norm(line_dir)

                    t0 = -(ds_x * cx + ds_y * cy + dc) / grad_norm_sq
                    p_on_line = np.array([cx + t0 * ds_x, cy + t0 * ds_y])

                    p_start = p_on_line - diag * line_dir
                    p_end = p_on_line + diag * line_dir
                    split_line = LineString([p_start, p_end])

                    split_res = split(g, split_line)
                    sub_geoms = (
                        split_res.geoms if hasattr(split_res, "geoms") else [split_res]
                    )
                    sub_polys.extend(
                        [sg for sg in sub_geoms if isinstance(sg, Polygon) and sg.area > area_epsilon]
                    )
                else:
                    sub_polys.append(g)

                for sp in sub_polys:
                    hc = ds_x * sp.centroid.x + ds_y * sp.centroid.y + dc
                    if operation == "lower":
                        if hc > tolerance_m:
                            src, s_idx = "b", j
                        elif hc < -tolerance_m:
                            src, s_idx = "a", i
                        else:
                            src, s_idx = "a", i  # deterministic for coplanar
                    else:  # upper
                        if hc > tolerance_m:
                            src, s_idx = "a", i
                        elif hc < -tolerance_m:
                            src, s_idx = "b", j
                        else:
                            src, s_idx = "a", i
                    pieces.append((sp, src, s_idx))
                    if len(pieces) > max_output_triangles:
                        raise ValueError("Envelope cell count exceeds output work budget")

    if len(pieces) == 0:
        return {
            "triangles": [],
            "contributors": [],
            "checks": {
                "empty": True,
                "max_adjustment": 0.0,
                "input_triangles_a": int(len(arr_a)),
                "input_triangles_b": int(len(arr_b)),
                "output_triangles": 0,
            },
            "coverage": "intersection",
        }

    # Collect all boundary lines for conforming planar noding
    boundary_lines: list[LineString] = []
    for p, _, _ in pieces:
        coords = list(p.exterior.coords)
        for k in range(len(coords) - 1):
            boundary_lines.append(LineString([coords[k], coords[k + 1]]))

    noded = node(MultiLineString(boundary_lines))
    raw_faces = list(polygonize(noded))

    # Sort faces deterministically by centroid coordinates
    faces = sorted(
        [f for f in raw_faces if f.area > area_epsilon],
        key=lambda f: (round(f.centroid.x, 8), round(f.centroid.y, 8)),
    )

    piece_polys = [p for p, _, _ in pieces]
    tree_pieces = STRtree(piece_polys)

    raw_triangles: list[list[list[float]]] = []
    contributors: list[dict[str, Any]] = []

    for f in faces:
        rep = f.representative_point()
        candidates = tree_pieces.query(rep, predicate="intersects")
        chosen_piece_idx: int | None = None
        for c_idx in sorted(candidates):
            if piece_polys[c_idx].contains(rep) or piece_polys[c_idx].buffer(1e-9).contains(rep):
                chosen_piece_idx = c_idx
                break

        if chosen_piece_idx is None:
            # Fallback to centroid
            c_pt = f.centroid
            for c_idx in sorted(tree_pieces.query(c_pt, predicate="intersects")):
                if piece_polys[c_idx].contains(c_pt) or piece_polys[c_idx].buffer(1e-9).contains(c_pt):
                    chosen_piece_idx = c_idx
                    break

        if chosen_piece_idx is None:
            continue

        _, src, s_idx = pieces[chosen_piece_idx]
        sx, sy, sc = planes_a[s_idx] if src == "a" else planes_b[s_idx]

        coords = list(f.exterior.coords)[:-1]
        if not f.exterior.is_ccw:
            coords = coords[::-1]

        # Deduplicate consecutive micro-step vertices
        clean_coords: list[tuple[float, float]] = []
        for pt in coords:
            if not clean_coords or math.hypot(pt[0] - clean_coords[-1][0], pt[1] - clean_coords[-1][1]) > tolerance_m:
                clean_coords.append((float(pt[0]), float(pt[1])))
        if (
            len(clean_coords) > 1
            and math.hypot(clean_coords[0][0] - clean_coords[-1][0], clean_coords[0][1] - clean_coords[-1][1]) <= tolerance_m
        ):
            clean_coords.pop()

        if len(clean_coords) < 3:
            continue

        if len(clean_coords) == 3:
            tri_3d = [[x, y, float(sx * x + sy * y + sc)] for x, y in clean_coords]
            signed_area = 0.5 * (
                (tri_3d[1][0] - tri_3d[0][0]) * (tri_3d[2][1] - tri_3d[0][1])
                - (tri_3d[2][0] - tri_3d[0][0]) * (tri_3d[1][1] - tri_3d[0][1])
            )
            if signed_area < 0:
                tri_3d = [tri_3d[0], tri_3d[2], tri_3d[1]]
            raw_triangles.append(tri_3d)
            contributors.append({"source": src, "triangle_index": int(s_idx)})
        else:
            # Centroid fan for convex polygon with 4+ vertices
            cx = float(sum(p[0] for p in clean_coords) / len(clean_coords))
            cy = float(sum(p[1] for p in clean_coords) / len(clean_coords))
            cz = float(sx * cx + sy * cy + sc)
            cp = [cx, cy, cz]
            for k in range(len(clean_coords)):
                p1 = clean_coords[k]
                p2 = clean_coords[(k + 1) % len(clean_coords)]
                z1 = float(sx * p1[0] + sy * p1[1] + sc)
                z2 = float(sx * p2[0] + sy * p2[1] + sc)
                tri_3d = [cp, [p1[0], p1[1], z1], [p2[0], p2[1], z2]]
                signed_area = 0.5 * (
                    (tri_3d[1][0] - tri_3d[0][0]) * (tri_3d[2][1] - tri_3d[0][1])
                    - (tri_3d[2][0] - tri_3d[0][0]) * (tri_3d[1][1] - tri_3d[0][1])
                )
                if signed_area < 0:
                    tri_3d = [tri_3d[0], tri_3d[2], tri_3d[1]]
                if abs(signed_area) > area_epsilon:
                    raw_triangles.append(tri_3d)
                    contributors.append({"source": src, "triangle_index": int(s_idx)})

    if len(raw_triangles) > max_output_triangles:
        raise ValueError(
            f"Output triangles count ({len(raw_triangles)}) exceeds budget ({max_output_triangles})"
        )

    # Unify shared vertices within tolerance_m and reject conflicting Z
    cell_size = max(tolerance_m * 2.0, 1e-6)
    grid: dict[tuple[int, int], list[list[float]]] = {}
    max_adjustment = 0.0

    def unify_vertex(pt: list[float]) -> list[float]:
        nonlocal max_adjustment
        x, y, z = pt[0], pt[1], pt[2]
        cx_idx = int(math.floor(x / cell_size))
        cy_idx = int(math.floor(y / cell_size))

        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                bucket = (cx_idx + dx, cy_idx + dy)
                if bucket in grid:
                    for rep in grid[bucket]:
                        dist_xy = math.hypot(x - rep[0], y - rep[1])
                        if dist_xy <= tolerance_m:
                            diff_z = abs(z - rep[2])
                            if diff_z > tolerance_m:
                                raise ValueError(
                                    f"Conflicting Z at ({x + min_x}, {y + min_y}): "
                                    f"{z} vs {rep[2]} exceeds tolerance {tolerance_m}"
                                )
                            adj = max(dist_xy, diff_z)
                            if adj > max_adjustment:
                                max_adjustment = adj
                            return rep

        rep = [float(x), float(y), float(z)]
        grid.setdefault((cx_idx, cy_idx), []).append(rep)
        return rep

    final_triangles: list[list[list[float]]] = []
    final_contributors: list[dict[str, Any]] = []
    height_error = 0.0
    for tri, contributor in zip(raw_triangles, contributors):
        u0 = unify_vertex(tri[0])
        u1 = unify_vertex(tri[1])
        u2 = unify_vertex(tri[2])
        if (u0 is u1) or (u1 is u2) or (u2 is u0):
            continue
        w0 = [float(u0[0] + min_x), float(u0[1] + min_y), float(u0[2])]
        w1 = [float(u1[0] + min_x), float(u1[1] + min_y), float(u1[2])]
        w2 = [float(u2[0] + min_x), float(u2[1] + min_y), float(u2[2])]
        area2d = 0.5 * ((w1[0] - w0[0]) * (w2[1] - w0[1]) - (w2[0] - w0[0]) * (w1[1] - w0[1]))
        if area2d <= area_epsilon:
            continue
        sx, sy, sc = (planes_a if contributor["source"] == "a" else planes_b)[contributor["triangle_index"]]
        height_error = max(height_error, *(abs(pt[2] - (sx * (pt[0] - min_x) + sy * (pt[1] - min_y) + sc))
                                         for pt in (w0, w1, w2)))
        final_triangles.append([w0, w1, w2])
        final_contributors.append(contributor)

    # Independently check the complete footprint, including holes, rather
    # than merely counting output triangles or trusting a successful split.
    domain = intersection(union_all(local_polys_a, grid_size=0),
                          union_all(local_polys_b, grid_size=0), grid_size=0)
    output_polys = [Polygon([(p[0] - min_x, p[1] - min_y) for p in tri])
                    for tri in final_triangles]
    output = union_all(output_polys, grid_size=0)
    area_tolerance = tolerance_m * max(domain.length, 1.0)
    gap_area = domain.symmetric_difference(output).area
    overlap_area = max(0.0, sum(p.area for p in output_polys) - output.area)
    if gap_area > area_tolerance or overlap_area > area_tolerance or height_error > tolerance_m:
        raise ValueError("Envelope coverage, overlap or source-plane height check failed")

    return {
        "triangles": final_triangles,
        "contributors": final_contributors,
        "checks": {
            "empty": len(final_triangles) == 0,
            "max_adjustment": float(max_adjustment),
            "input_triangles_a": int(len(arr_a)),
            "input_triangles_b": int(len(arr_b)),
            "output_triangles": int(len(final_triangles)),
            "common_area_m2": float(domain.area),
            "output_area_m2": float(output.area),
            "coverage_gap_area_m2": float(gap_area),
            "overlap_area_m2": float(overlap_area),
            "area_tolerance_m2": float(area_tolerance),
            "roundoff_cell_area_m2": float(area_epsilon),
            "max_source_plane_height_error_m": float(height_error),
        },
        "coverage": "intersection",
    }
