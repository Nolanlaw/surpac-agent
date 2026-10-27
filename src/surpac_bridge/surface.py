"""
surpac_bridge.surface

2.5D Terrain surface geometry validation and verification.
Pure geometry validation in LOCAL_METRE_XYZ.
"""

import copy
import math
from decimal import Decimal, ROUND_FLOOR
from typing import Any


def contour_levels(min_z: float, max_z: float, interval_m: float) -> list[float]:
    """Inclusive, bounded levels from the user's decimal values, without floor drift."""
    if not all(math.isfinite(v) for v in (min_z,max_z,interval_m)):
        raise ValueError("Contour limits and interval must be finite")
    if interval_m<=0:
        raise ValueError("Contour interval_m must be a finite positive number")
    if min_z>max_z:
        raise ValueError("Contour min_z cannot exceed max_z")
    start,end,step=(Decimal(str(v)) for v in (min_z,max_z,interval_m))
    count=int(((end-start)/step).to_integral_value(rounding=ROUND_FLOOR))+1
    if count>1000:
        raise ValueError("At most 1000 contour levels are supported")
    return [float(start+i*step) for i in range(count)]


def _validate_tolerance(tolerance_m: float) -> float:
    if not isinstance(tolerance_m, (int, float)) or isinstance(tolerance_m, bool):
        raise ValueError("tolerance_m must be a numeric value")
    tol = float(tolerance_m)
    if not math.isfinite(tol) or tol <= 0.0:
        raise ValueError("tolerance_m must be a finite positive number")
    return tol


def _normalize_point_rows(rows: list[dict], min_points: int = 3) -> list[dict]:
    """Validate input row schema without mutating source rows."""
    if not isinstance(rows, list):
        raise ValueError("Surface input rows must be a list of dictionaries")
    if len(rows) < min_points:
        raise ValueError(f"Surface input requires at least {min_points} points (got {len(rows)})")
    if len(rows) > 5000:
        raise ValueError(f"Unsupported: surface input exceeds 5000 vertices limit (got {len(rows)})")

    clean_rows = []
    identities = set()

    for idx, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ValueError(f"Row {idx} is not a dictionary")

        # Validate identity keys
        for k in ("string_id", "segment_index", "point_index"):
            if k not in row:
                raise ValueError(f"Row {idx} missing required key: {k}")
            val = row[k]
            if isinstance(val, bool) or str(val) != str(int(val)):
                raise ValueError(f"Native point indices must be integers (got {k}={val})")

        sid = int(row["string_id"])
        seg = int(row["segment_index"])
        pid = int(row["point_index"])
        if sid < 1 or seg < 0 or pid < 0:
            raise ValueError(f"Invalid native point identity values at row {idx}")

        ident = (sid, seg, pid)
        if ident in identities:
            raise ValueError(f"Duplicate native point identity {ident}")
        identities.add(ident)

        # Validate coordinates
        xyz = []
        for axis in ("x", "y", "z"):
            if axis not in row:
                raise ValueError(f"Row {idx} missing coordinate {axis}")
            c = float(row[axis])
            if not math.isfinite(c):
                raise ValueError(f"Non-finite coordinate for {axis} at row {idx}")
            xyz.append(c)

        item = {
            "string_id": sid,
            "segment_index": seg,
            "point_index": pid,
            "x": xyz[0],
            "y": xyz[1],
            "z": xyz[2],
        }
        # Keep description fields if present
        for k, v in row.items():
            if k.startswith("d") and k[1:].isdigit():
                item[k] = str(v)
        clean_rows.append(item)

    return clean_rows


def _compute_2d_convex_hull(points_xy: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Compute 2D convex hull using Andrew's monotone chain algorithm."""
    pts = sorted(set(points_xy))
    if len(pts) <= 1:
        return pts
    if len(pts) == 2:
        return pts

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower = []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 1e-12:
            lower.pop()
        lower.append(p)

    upper = []
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 1e-12:
            upper.pop()
        upper.append(p)

    return lower[:-1] + upper[:-1]


def _polygon_area_and_perimeter(poly: list[tuple[float, float]]) -> tuple[float, float]:
    n = len(poly)
    if n < 3:
        return 0.0, 0.0
    area2 = 0.0
    perimeter = 0.0
    for i in range(n):
        j = (i + 1) % n
        area2 += poly[i][0] * poly[j][1] - poly[j][0] * poly[i][1]
        dx = poly[j][0] - poly[i][0]
        dy = poly[j][1] - poly[i][1]
        perimeter += math.hypot(dx, dy)
    return abs(area2) * 0.5, perimeter


def _check_breakline_pair(e1: tuple[dict, dict], e2: tuple[dict, dict], tol: float) -> None:
    """Check interaction between two breakline edges in 2D."""
    a, b = (e1[0]["x"], e1[0]["y"]), (e1[1]["x"], e1[1]["y"])
    c, d = (e2[0]["x"], e2[0]["y"]), (e2[1]["x"], e2[1]["y"])

    def dist(p1, p2):
        return math.hypot(p1[0] - p2[0], p1[1] - p2[1])

    # Check identical edges (duplicate boundary closure allowed)
    if (dist(a, c) <= tol and dist(b, d) <= tol) or (dist(a, d) <= tol and dist(b, c) <= tol):
        return

    # Check shared endpoints
    shared = []
    if dist(a, c) <= tol:
        shared.append((a, c, b, d))
    elif dist(a, d) <= tol:
        shared.append((a, d, b, c))
    elif dist(b, c) <= tol:
        shared.append((b, c, a, d))
    elif dist(b, d) <= tol:
        shared.append((b, d, a, c))

    if shared:
        # They share an endpoint. Check if collinear overlapping
        s1, s2, other1, other2 = shared[0]
        v1 = (other1[0] - s1[0], other1[1] - s1[1])
        v2 = (other2[0] - s2[0], other2[1] - s2[1])
        len1 = math.hypot(v1[0], v1[1])
        len2 = math.hypot(v2[0], v2[1])
        if len1 > tol and len2 > tol:
            cross_prod = (v1[0] * v2[1] - v1[1] * v2[0]) / (len1 * len2)
            dot_prod = (v1[0] * v2[0] + v1[1] * v2[1]) / (len1 * len2)
            if abs(cross_prod) < tol / max(len1, len2) and dot_prod > 0.0:
                raise ValueError("Collinear overlapping breaklines detected sharing an endpoint")
        return

    # Check T-intersections (a vertex lies in the interior of the other edge)
    def check_point_on_segment(pt, seg_start, seg_end, label):
        vx = seg_end[0] - seg_start[0]
        vy = seg_end[1] - seg_start[1]
        l2 = vx * vx + vy * vy
        if l2 <= tol * tol:
            return
        l = math.sqrt(l2)
        t = ((pt[0] - seg_start[0]) * vx + (pt[1] - seg_start[1]) * vy) / l2
        dist_perp = abs((pt[0] - seg_start[0]) * vy - (pt[1] - seg_start[1]) * vx) / l
        if dist_perp <= tol:
            delta = tol / l
            if delta < t < 1.0 - delta:
                raise ValueError(
                    f"T-intersection detected between breaklines without explicit shared vertex: {label}"
                )

    check_point_on_segment(c, a, b, "vertex on edge")
    check_point_on_segment(d, a, b, "vertex on edge")
    check_point_on_segment(a, c, d, "vertex on edge")
    check_point_on_segment(b, c, d, "vertex on edge")

    # Check interior crossing
    def ccw(p1, p2, p3):
        return (p2[0] - p1[0]) * (p3[1] - p1[1]) - (p2[1] - p1[1]) * (p3[0] - p1[0])

    cp1 = ccw(a, b, c)
    cp2 = ccw(a, b, d)
    cp3 = ccw(c, d, a)
    cp4 = ccw(c, d, b)

    if (cp1 * cp2 < 0.0) and (cp3 * cp4 < 0.0):
        raise ValueError("Breaklines cross each other in the XY plane")

    # Check collinear partial overlap
    l_ab = math.hypot(b[0] - a[0], b[1] - a[1])
    if l_ab > tol:
        dist_c = abs(cp1) / l_ab
        dist_d = abs(cp2) / l_ab
        if dist_c <= tol and dist_d <= tol:
            # Both C and D lie on line AB
            vx = (b[0] - a[0]) / l_ab
            vy = (b[1] - a[1]) / l_ab
            t_c = (c[0] - a[0]) * vx + (c[1] - a[1]) * vy
            t_d = (d[0] - a[0]) * vx + (d[1] - a[1]) * vy
            min_cd = min(t_c, t_d)
            max_cd = max(t_c, t_d)
            overlap_start = max(0.0, min_cd)
            overlap_end = min(l_ab, max_cd)
            if (overlap_end - overlap_start) > tol:
                raise ValueError("Breaklines partially overlap collinearly")


def validate_surface_input(rows: list[dict], *, breaklines: bool, tolerance_m: float) -> dict:
    """
    Validate 2.5D terrain surface input points and optional breaklines.

    Parameters:
        rows: list of point row dictionaries (source attrs immutable).
        breaklines: whether to enforce breakline topology constraints.
        tolerance_m: spatial tolerance in metres (> 0).

    Returns:
        Summary dict with short checks, counts, area and bounds.
    """
    tol = _validate_tolerance(tolerance_m)
    clean_rows = _normalize_point_rows(rows)

    min_x = min(r["x"] for r in clean_rows)
    max_x = max(r["x"] for r in clean_rows)
    min_y = min(r["y"] for r in clean_rows)
    max_y = max(r["y"] for r in clean_rows)
    min_z = min(r["z"] for r in clean_rows)
    max_z = max(r["z"] for r in clean_rows)

    # Origin shift for numerical stability
    origin_x = min_x
    origin_y = min_y

    # Check pairwise XY proximity and distinct Z
    n = len(clean_rows)
    unique_xy_clusters: list[list[dict]] = []

    for r in clean_rows:
        rx, ry, rz = r["x"], r["y"], r["z"]
        matched = False
        for cluster in unique_xy_clusters:
            c0 = cluster[0]
            d_xy = math.hypot(rx - c0["x"], ry - c0["y"])
            if d_xy <= tol:
                # Within tolerance distance
                if abs(rz - c0["z"]) > tol:
                    raise ValueError(
                        f"Points have same XY coordinates (within tol {tol}m) but distinct Z "
                        f"({rz} vs {c0['z']}), violating 2.5D terrain surface assumption"
                    )
                if d_xy > 1e-9:
                    raise ValueError(
                        f"Points have too close unequal XY coordinates ({d_xy:.6f}m < tolerance {tol}m)"
                    )
                cluster.append(r)
                matched = True
                break
        if not matched:
            unique_xy_clusters.append([r])

    if len(unique_xy_clusters) < 3:
        raise ValueError(
            f"Surface input has fewer than 3 unique XY points (got {len(unique_xy_clusters)})"
        )

    # Check collinearity of unique XY points
    unique_pts_shifted = [
        (cluster[0]["x"] - origin_x, cluster[0]["y"] - origin_y)
        for cluster in unique_xy_clusters
    ]

    # Find two points farthest apart
    max_d = 0.0
    best_pair = (unique_pts_shifted[0], unique_pts_shifted[1])
    m = len(unique_pts_shifted)
    for i in range(m):
        for j in range(i + 1, m):
            d = math.hypot(
                unique_pts_shifted[i][0] - unique_pts_shifted[j][0],
                unique_pts_shifted[i][1] - unique_pts_shifted[j][1],
            )
            if d > max_d:
                max_d = d
                best_pair = (unique_pts_shifted[i], unique_pts_shifted[j])

    if max_d <= tol:
        raise ValueError("All points have identical XY coordinates")

    p_a, p_b = best_pair
    vx = p_b[0] - p_a[0]
    vy = p_b[1] - p_a[1]
    max_perp = 0.0
    for p in unique_pts_shifted:
        perp = abs((p[0] - p_a[0]) * vy - (p[1] - p_a[1]) * vx) / max_d
        if perp > max_perp:
            max_perp = perp

    if max_perp <= tol:
        raise ValueError("All points are collinear in the XY plane; cannot form a 2.5D surface")

    # Compute convex hull
    hull_poly_shifted = _compute_2d_convex_hull(unique_pts_shifted)
    hull_area, hull_perimeter = _polygon_area_and_perimeter(hull_poly_shifted)
    if hull_area <= 1e-8:
        raise ValueError("Convex hull area of input points is zero or degenerate")

    # Breaklines validation
    breakline_edges = []
    segments_by_id: dict[tuple[int, int], list[dict]] = {}
    for r in clean_rows:
        key = (r["string_id"], r["segment_index"])
        segments_by_id.setdefault(key, []).append(r)

    for key, seg_pts in segments_by_id.items():
        seg_pts.sort(key=lambda p: p["point_index"])
        for i in range(len(seg_pts) - 1):
            p1 = seg_pts[i]
            p2 = seg_pts[i + 1]
            edge_len = math.hypot(p2["x"] - p1["x"], p2["y"] - p1["y"])
            if breaklines and edge_len < tol:
                raise ValueError(
                    f"Degenerate segment edge in string {p1['string_id']} segment {p1['segment_index']}: "
                    f"length {edge_len:.6f}m < tolerance {tol}m"
                )
            breakline_edges.append((p1, p2))

    if breaklines:
        num_edges = len(breakline_edges)
        for i in range(num_edges):
            for j in range(i + 1, num_edges):
                _check_breakline_pair(breakline_edges[i], breakline_edges[j], tol)

    return {
        "input_validated": True,
        "point_count": len(clean_rows),
        "unique_xy_count": len(unique_xy_clusters),
        "breaklines_enabled": breaklines,
        "breakline_segment_count": len(segments_by_id),
        "breakline_edge_count": len(breakline_edges),
        "convex_hull_area_m2": round(hull_area, 6),
        "plan_area_m2": round(hull_area, 6),
        "convex_hull_perimeter_m": round(hull_perimeter, 6),
        "tolerance_m": tol,
        "bounds": {
            "min_x": round(min_x, 6),
            "max_x": round(max_x, 6),
            "min_y": round(min_y, 6),
            "max_y": round(max_y, 6),
            "min_z": round(min_z, 6),
            "max_z": round(max_z, 6),
        },
    }


def _barycentric(p, a, b, c):
    """Compute 2D barycentric coordinates of point p in triangle abc."""
    v0 = (b[0] - a[0], b[1] - a[1])
    v1 = (c[0] - a[0], c[1] - a[1])
    v2 = (p[0] - a[0], p[1] - a[1])
    d00 = v0[0] * v0[0] + v0[1] * v0[1]
    d01 = v0[0] * v1[0] + v0[1] * v1[1]
    d11 = v1[0] * v1[0] + v1[1] * v1[1]
    d20 = v2[0] * v0[0] + v2[1] * v0[1]
    d21 = v2[0] * v1[0] + v2[1] * v1[1]
    denom = d00 * d11 - d01 * d01
    if abs(denom) < 1e-15:
        return None
    v = (d11 * d20 - d01 * d21) / denom
    w = (d00 * d21 - d01 * d20) / denom
    u = 1.0 - v - w
    return u, v, w


def _verify_mesh_embedding(vertices, edges, tol):
    """Reject crossed/T-junction edges and interior boundary loops.

    Equal total area alone cannot distinguish a hole from an equal-size overlap.
    A sparse spatial grid keeps comparisons local for ordinary terrain meshes.
    """
    ox = min(p[0] for p in vertices)
    oy = min(p[1] for p in vertices)
    span = max(max(p[0] for p in vertices) - ox, max(p[1] for p in vertices) - oy)
    cell = max(tol * 2, span / max(1, int(math.sqrt(len(edges)))))
    grid = {}
    previous = []
    for edge in edges:
        a, b = (vertices[k] for k in edge)
        xs = range(math.floor((min(a[0], b[0]) - ox - tol) / cell),
                   math.floor((max(a[0], b[0]) - ox + tol) / cell) + 1)
        ys = range(math.floor((min(a[1], b[1]) - oy - tol) / cell),
                   math.floor((max(a[1], b[1]) - oy + tol) / cell) + 1)
        bins = [(x,y) for x in xs for y in ys]
        candidates = {i for key in bins for i in grid.get(key, ())}
        pair = tuple(dict(x=p[0], y=p[1], z=p[2]) for p in (a,b))
        for i in candidates:
            try:
                _check_breakline_pair(pair, previous[i], tol)
            except ValueError as error:
                raise ValueError("Mesh edges cross, overlap or intersect without a shared vertex: " + str(error)) from error
        index = len(previous)
        previous.append(pair)
        for key in bins:
            grid.setdefault(key, []).append(index)
    hull = _compute_2d_convex_hull([(p[0]-ox, p[1]-oy) for p in vertices])
    def on_edge(p, a, b):
        vx, vy = b[0]-a[0], b[1]-a[1]
        length = math.hypot(vx, vy)
        t = ((p[0]-a[0])*vx + (p[1]-a[1])*vy) / (length*length)
        return -tol/length <= t <= 1+tol/length and abs((p[0]-a[0])*vy - (p[1]-a[1])*vx)/length <= tol
    for edge, count in edges.items():
        if count == 1:
            pair = [(vertices[k][0]-ox, vertices[k][1]-oy) for k in edge]
            if not any(all(on_edge(p, a, b) for p in pair)
                       for a,b in zip(hull, hull[1:]+hull[:1])):
                raise ValueError("Mesh has an interior boundary/hole or overlapping faces; convex-hull terrain required")


def _verify_contour_edge(p1, p2, level, triangles, tol):
    """Clip the whole segment against every TIN triangle, then check affine Z.

    Checking endpoints and three fixed samples can skip a narrow ridge. On each
    clipped triangle interval Z is affine, so its endpoint errors bound the full
    interval and the union must cover the complete contour segment.
    """
    length = math.hypot(p2["x"]-p1["x"], p2["y"]-p1["y"])
    if length <= tol:
        raise ValueError("Contour edge is degenerate")
    intervals = []
    for tri in triangles:
        left = _barycentric((p1["x"],p1["y"]), tri["p0"], tri["p1"], tri["p2"])
        right = _barycentric((p2["x"],p2["y"]), tri["p0"], tri["p1"], tri["p2"])
        if left is None or right is None:
            continue
        lo, hi = 0., 1.
        for alpha, omega in zip(left, right):
            beta = omega-alpha
            if abs(beta) <= 1e-14:
                if alpha < -1e-10:
                    lo, hi = 1., 0.
                    break
            elif beta > 0:
                lo = max(lo, -alpha/beta)
            else:
                hi = min(hi, -alpha/beta)
        if hi-lo > 1e-12:
            for t in (lo, hi):
                weights = [a+t*(b-a) for a,b in zip(left,right)]
                z = sum(w*tri[k][2] for w,k in zip(weights, ("p0","p1","p2")))
                if abs(z-level) > tol:
                    raise ValueError("Contour edge departs from surface elevation between triangle intersections")
            intervals.append((lo,hi))
    end = 0.
    for lo,hi in sorted(intervals):
        if lo > end + tol/length:
            raise ValueError("Contour edge extends outside mesh surface boundary")
        end = max(end,hi)
    if end < 1-tol/length:
        raise ValueError("Contour edge extends outside mesh surface boundary")


def verify_surface(
    rows: list[dict],
    triangles: list[tuple],
    *,
    breaklines: bool,
    tolerance_m: float,
    contour_rows: list[dict] | None = None,
    contour_spec: dict | None = None,
) -> dict:
    """
    Verify native surface mesh against 2.5D terrain input points and constraints.

    Parameters:
        rows: list of point row dictionaries.
        triangles: list of tuples (object_id, trisolation_id, triangle_id, x0, y0, z0, x1, y1, z1, x2, y2, z2).
        breaklines: whether breaklines are required in the mesh.
        tolerance_m: spatial tolerance in metres.
        contour_rows: optional list of contour point row dictionaries.
        contour_spec: optional dict with min_z, max_z, interval_m.

    Returns:
        Verification summary dict.
    """
    tol = _validate_tolerance(tolerance_m)
    input_summary = validate_surface_input(rows, breaklines=breaklines, tolerance_m=tol)
    clean_rows = _normalize_point_rows(rows)

    if not triangles:
        raise ValueError("Mesh verification contains no triangles")
    if len(triangles) > 20000:
        raise ValueError("Terrain mesh exceeds 20000 supported triangles")

    origin_x = input_summary["bounds"]["min_x"]
    origin_y = input_summary["bounds"]["min_y"]

    parsed_triangles = []
    mesh_vertices = []
    triangle_keys = set()
    edge_counts: dict[tuple[int, int], int] = {}
    total_mesh_area = 0.0

    def quantize_pt(pt):
        return (round(pt[0] / tol) * tol, round(pt[1] / tol) * tol, round(pt[2] / tol) * tol)

    v_map: dict[tuple[float, float, float], int] = {}

    def get_vertex_id(x, y, z):
        q = quantize_pt((x, y, z))
        # find existing within tolerance
        for existing_q, v_id in v_map.items():
            if (
                math.hypot(x - mesh_vertices[v_id][0], y - mesh_vertices[v_id][1]) <= tol
                and abs(z - mesh_vertices[v_id][2]) <= tol
            ):
                return v_id
        v_id = len(mesh_vertices)
        mesh_vertices.append((x, y, z))
        v_map[q] = v_id
        return v_id

    for idx, tri in enumerate(triangles):
        if len(tri) != 12:
            raise ValueError(f"Triangle {idx} does not have 12 values")
        coords = [float(v) for v in tri[3:12]]
        if not all(math.isfinite(c) for c in coords):
            raise ValueError(f"Mesh has non-finite coordinates in triangle {idx}")

        p0 = (coords[0], coords[1], coords[2])
        p1 = (coords[3], coords[4], coords[5])
        p2 = (coords[6], coords[7], coords[8])

        # 2D signed area
        u0, v0 = p0[0] - origin_x, p0[1] - origin_y
        u1, v1 = p1[0] - origin_x, p1[1] - origin_y
        u2, v2 = p2[0] - origin_x, p2[1] - origin_y
        area2d = 0.5 * ((u1 - u0) * (v2 - v0) - (u2 - u0) * (v1 - v0))
        if abs(area2d) <= 1e-12:
            raise ValueError(f"Degenerate triangle with zero 2D area at index {idx}")
        total_mesh_area += abs(area2d)

        v0_id = get_vertex_id(*p0)
        v1_id = get_vertex_id(*p1)
        v2_id = get_vertex_id(*p2)

        if v0_id == v1_id or v1_id == v2_id or v2_id == v0_id:
            raise ValueError(f"Degenerate triangle with duplicate vertices at index {idx}")

        tri_key = tuple(sorted((v0_id, v1_id, v2_id)))
        if tri_key in triangle_keys:
            raise ValueError(f"Duplicate triangle face in mesh at index {idx}")
        triangle_keys.add(tri_key)

        # Edges
        edges = [
            tuple(sorted((v0_id, v1_id))),
            tuple(sorted((v1_id, v2_id))),
            tuple(sorted((v2_id, v0_id))),
        ]
        for e in edges:
            edge_counts[e] = edge_counts.get(e, 0) + 1

        parsed_triangles.append({
            "p0": p0,
            "p1": p1,
            "p2": p2,
            "v_ids": (v0_id, v1_id, v2_id),
            "area2d": area2d,
            "bbox": (
                min(p0[0], p1[0], p2[0]) - tol,
                max(p0[0], p1[0], p2[0]) + tol,
                min(p0[1], p1[1], p2[1]) - tol,
                max(p0[1], p1[1], p2[1]) + tol,
            ),
        })

    # Check shared edge count <= 2 (manifold surface)
    for e, count in edge_counts.items():
        if count > 2:
            raise ValueError(f"Non-manifold mesh: edge {e} shared by {count} triangles (> 2)")
    _verify_mesh_embedding(mesh_vertices, edge_counts, tol)

    # Verify every mesh vertex matches an input point (reject unexpected vertices)
    for v_id, mv in enumerate(mesh_vertices):
        matched = False
        for r in clean_rows:
            if (
                math.hypot(mv[0] - r["x"], mv[1] - r["y"]) <= tol
                and abs(mv[2] - r["z"]) <= tol
            ):
                matched = True
                break
        if not matched:
            raise ValueError(
                f"Mesh contains unexpected vertex ({mv[0]}, {mv[1]}, {mv[2]}) not present in input source"
            )

    # Verify every unique input point matches a mesh vertex
    max_xy_err = 0.0
    max_z_err = 0.0
    for r in clean_rows:
        matched = False
        for mv in mesh_vertices:
            d_xy = math.hypot(mv[0] - r["x"], mv[1] - r["y"])
            d_z = abs(mv[2] - r["z"])
            if d_xy <= tol and d_z <= tol:
                matched = True
                max_xy_err = max(max_xy_err, d_xy)
                max_z_err = max(max_z_err, d_z)
                break
        if not matched:
            raise ValueError(
                f"Input point ({r['x']}, {r['y']}, {r['z']}) missing from mesh surface"
            )

    # Area comparison against convex hull
    hull_area = input_summary["convex_hull_area_m2"]
    hull_perim = input_summary["convex_hull_perimeter_m"]
    area_tol = max(1e-4, tol * hull_perim + 1e-4 * hull_area)

    if total_mesh_area > hull_area + area_tol:
        raise ValueError(
            f"Mesh triangles overlap: total area {total_mesh_area:.4f}m2 exceeds convex hull area {hull_area:.4f}m2"
        )
    if total_mesh_area < hull_area - area_tol:
        raise ValueError(
            f"Mesh has holes or incomplete coverage: total area {total_mesh_area:.4f}m2 is less than convex hull area {hull_area:.4f}m2"
        )

    # Breakline constraint verification
    if breaklines:
        # Group clean rows into breaklines
        segments_by_id: dict[tuple[int, int], list[dict]] = {}
        for r in clean_rows:
            segments_by_id.setdefault((r["string_id"], r["segment_index"]), []).append(r)

        for key, seg_pts in segments_by_id.items():
            seg_pts.sort(key=lambda p: p["point_index"])
            for i in range(len(seg_pts) - 1):
                p_a = seg_pts[i]
                p_b = seg_pts[i + 1]
                ab_len = math.hypot(p_b["x"] - p_a["x"], p_b["y"] - p_a["y"])
                if ab_len <= tol:
                    continue

                # Find subedges along ab in the mesh
                covered_intervals = []
                for e in edge_counts:
                    u = mesh_vertices[e[0]]
                    v = mesh_vertices[e[1]]

                    def project_on_ab(pt):
                        d_xy = math.hypot(p_b["x"] - p_a["x"], p_b["y"] - p_a["y"])
                        vx = (p_b["x"] - p_a["x"]) / d_xy
                        vy = (p_b["y"] - p_a["y"]) / d_xy
                        t = (pt[0] - p_a["x"]) * vx + (pt[1] - p_a["y"]) * vy
                        dist_p = abs((pt[0] - p_a["x"]) * vy - (pt[1] - p_a["y"]) * vx)
                        # Check 3D Z interpolation
                        t_norm = t / d_xy
                        expected_z = (1.0 - t_norm) * p_a["z"] + t_norm * p_b["z"]
                        dist_z = abs(pt[2] - expected_z)
                        if dist_p <= tol and dist_z <= tol and -tol <= t <= d_xy + tol:
                            return t
                        return None

                    t_u = project_on_ab(u)
                    t_v = project_on_ab(v)
                    if t_u is not None and t_v is not None and abs(t_u - t_v) > tol:
                        covered_intervals.append((min(t_u, t_v), max(t_u, t_v)))

                # Check if covered_intervals cover [0, ab_len]
                covered_intervals.sort()
                current_end = 0.0
                for start_t, end_t in covered_intervals:
                    if start_t <= current_end + tol:
                        current_end = max(current_end, end_t)
                    else:
                        break
                if current_end < ab_len - tol:
                    raise ValueError(
                        f"Required breakline edge ({p_a['x']}, {p_a['y']}) -> ({p_b['x']}, {p_b['y']}) "
                        f"missing or incomplete in mesh"
                    )

    # Contour verification
    contour_status = "NOT_REQUESTED"
    contours_verified = False
    contour_vertex_count = 0
    contour_segment_count = 0
    seen_levels = set()

    if contour_spec is not None:
        for k in ("min_z", "max_z", "interval_m"):
            if k not in contour_spec:
                raise ValueError(f"contour_spec missing key: {k}")
        c_min = float(contour_spec["min_z"])
        c_max = float(contour_spec["max_z"])
        c_step = float(contour_spec["interval_m"])
        levels = contour_levels(c_min,c_max,c_step)

        t_min_z = input_summary["bounds"]["min_z"]
        t_max_z = input_summary["bounds"]["max_z"]
        interior_levels = [
            lvl for lvl in levels
            if t_min_z + tol < lvl < t_max_z - tol
        ]

        if not contour_rows:
            if len(interior_levels) == 0:
                contour_status = "NO_CONTOURS"
                contours_verified = True
            else:
                raise ValueError(
                    f"Expected contour outputs for interior levels {interior_levels} on surface "
                    f"[{t_min_z}, {t_max_z}], but contour_rows is empty"
                )
        else:
            clean_contours = _normalize_point_rows(contour_rows, min_points=1)
            contour_vertex_count = len(clean_contours)
            contour_segments: dict[tuple[int, int], list[dict]] = {}
            for cr in clean_contours:
                contour_segments.setdefault((cr["string_id"], cr["segment_index"]), []).append(cr)
            contour_segment_count = len(contour_segments)

            def interpolate_mesh_z(pt_xy):
                for tri in parsed_triangles:
                    bbox = tri["bbox"]
                    if not (bbox[0] <= pt_xy[0] <= bbox[1] and bbox[2] <= pt_xy[1] <= bbox[3]):
                        continue
                    bary = _barycentric(pt_xy, tri["p0"], tri["p1"], tri["p2"])
                    if bary is not None:
                        u, v, w = bary
                        if u >= -1e-5 and v >= -1e-5 and w >= -1e-5:
                            return u * tri["p0"][2] + v * tri["p1"][2] + w * tri["p2"][2]
                return None

            for seg_key, c_pts in contour_segments.items():
                c_pts.sort(key=lambda p: p["point_index"])
                target_level = None
                for pt in c_pts:
                    pz = pt["z"]
                    # Find matching requested level
                    matching = [lvl for lvl in levels if abs(pz - lvl) <= tol]
                    if not matching:
                        raise ValueError(
                            f"Contour vertex Z={pz} does not match any requested contour level {levels}"
                        )
                    matched_lvl = matching[0]
                    if target_level is None:
                        target_level = matched_lvl
                    elif abs(matched_lvl - target_level) > 1e-9:
                        raise ValueError(
                            f"Contour segment {seg_key} has vertices on different contour levels "
                            f"({target_level} vs {matched_lvl})"
                        )

                    # Check if vertex lies on mesh surface
                    surf_z = interpolate_mesh_z((pt["x"], pt["y"]))
                    if surf_z is None:
                        raise ValueError(
                            f"Contour vertex ({pt['x']}, {pt['y']}) lies outside mesh boundary"
                        )
                    if abs(surf_z - pz) > tol:
                        raise ValueError(
                            f"Contour vertex elevation {pz} departs from surface elevation {surf_z:.4f}"
                        )

                # Verify every piece of every contour edge, including narrow ridges.
                for i in range(len(c_pts) - 1):
                    p1 = c_pts[i]
                    p2 = c_pts[i + 1]
                    _verify_contour_edge(p1, p2, target_level, parsed_triangles, tol)
                    seen_levels.add(target_level)
            missing_levels = [v for v in interior_levels if not any(abs(v-s) <= tol for s in seen_levels)]
            if missing_levels:
                raise ValueError(f"Missing requested interior contour levels: {missing_levels}")

            contour_status = "VERIFIED"
            contours_verified = True

    elif contour_rows is not None and len(contour_rows) > 0:
        raise ValueError("Contour rows require an explicit requested level specification")

    return {
        "surface_verified": True,
        "input_point_count": len(clean_rows),
        "mesh_vertex_count": len(mesh_vertices),
        "mesh_triangle_count": len(triangles),
        "mesh_xy_area_m2": round(total_mesh_area, 6),
        "plan_area_m2": round(total_mesh_area, 6),
        "convex_hull_area_m2": round(hull_area, 6),
        "area_diff_m2": round(abs(total_mesh_area - hull_area), 6),
        "max_xy_error_m": round(max_xy_err, 6),
        "max_z_error_m": round(max_z_err, 6),
        "tolerance_m": tol,
        "breaklines_verified": True if breaklines else False,
        "contour_status": contour_status,
        "contours_verified": contours_verified,
        "contour_vertex_count": contour_vertex_count,
        "contour_segment_count": contour_segment_count,
        "contour_level_count": len(seen_levels),
    }
