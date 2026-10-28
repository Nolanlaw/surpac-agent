"""Project native vertices and solve view drags without desktop input."""
from __future__ import annotations

import math

from .view_ray import make_view_ray


def _numbers(value, length, label):
    if (not isinstance(value, (list, tuple)) or len(value) != length
            or any(isinstance(v, bool) or not isinstance(v, (int, float))
                   or not math.isfinite(v) for v in value)):
        raise ValueError(f"{label} requires {length} finite numbers")
    return tuple(float(v) for v in value)


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def _frame(rows, viewport, image_size):
    size = _numbers(image_size, 2, "Image dimensions")
    if any(v <= 0 or not v.is_integer() for v in size):
        raise ValueError("Image dimensions must be positive integers")
    if not isinstance(rows, list) or not rows:
        raise ValueError("Native geometry must contain vertices")
    points = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("A native vertex must be a dictionary")
        for name, minimum in (("string_id", 1), ("segment_index", 0), ("point_index", 0)):
            if type(row.get(name)) is not int or row[name] < minimum:
                raise ValueError(f"Invalid vertex {name}")
        points.append(_numbers([row.get(k) for k in "xyz"], 3, "Vertex XYZ"))
    bounds = {axis: [min(p[i] for p in points), max(p[i] for p in points)]
              for i, axis in enumerate("xyz")}
    ray = make_view_ray(viewport, [(v - 1) / 2 for v in size], bounds, list(size))
    plane = viewport["camera_before"]["framing"]
    center = tuple(plane["center"])
    horizontal = tuple((r - l) / 2 for l, r in zip(plane["left"], plane["right"]))
    vertical = tuple((t - b) / 2 for b, t in zip(plane["bottom"], plane["top"]))
    hh, vv, hv = _dot(horizontal, horizontal), _dot(vertical, vertical), _dot(horizontal, vertical)
    determinant = hh * vv - hv * hv
    if not math.isfinite(determinant) or determinant <= hh * vv * 1e-12:
        raise ValueError("Captured viewport basis is singular")
    dual_h = tuple((vv * h - hv * v) / determinant for h, v in zip(horizontal, vertical))
    dual_v = tuple((hh * v - hv * h) / determinant for h, v in zip(horizontal, vertical))

    def project(point):
        difference = tuple(p - c for p, c in zip(point, center))
        result = [(1 + _dot(difference, dual_h)) * size[0] / 2 - 0.5,
                  (1 - _dot(difference, dual_v)) * size[1] / 2 - 0.5]
        if not all(math.isfinite(v) for v in result):
            raise ValueError("Projected vertex is not finite")
        return result

    columns = [(size[0] * h / 2, -size[1] * v / 2) for h, v in zip(dual_h, dual_v)]
    return points, size, ray, horizontal, vertical, columns, project


def _pixel(value, size):
    pixel = _numbers(value, 2, "Image pixel")
    if any(not 0 <= p < s for p, s in zip(pixel, size)):
        raise ValueError("Image pixel lies outside the captured image")
    return pixel


def pick_vertices(rows, viewport, image_size, pixel, *, tolerance_pixels=8.0, max_hits=20):
    """Return bounded geometric candidates, including overlapping depth alternatives."""
    points, size, ray, _, _, _, project = _frame(rows, viewport, image_size)
    requested = _pixel(pixel, size)
    tolerance = _numbers([tolerance_pixels], 1, "Pixel tolerance")[0]
    if not 0 < tolerance <= 100 or type(max_hits) is not int or not 1 <= max_hits <= 200:
        raise ValueError("Use positive tolerance <=100 pixels and 1..200 hits")
    hits = []
    for flat_index, (row, point) in enumerate(zip(rows, points)):
        screen = project(point)
        if any(not 0 <= p < s for p, s in zip(screen, size)):
            continue
        distance = math.hypot(*(a - b for a, b in zip(screen, requested)))
        if distance <= tolerance:
            depth = _dot(tuple(p - o for p, o in zip(point, ray["origin"])), ray["direction"])
            hits.append(dict(string_id=row["string_id"], segment_index=row["segment_index"],
                point_index=row["point_index"], flat_index=flat_index, xyz=list(point),
                pixel=screen, distance_pixels=distance, depth=depth, d1=row.get("d1", "")))
    hits.sort(key=lambda h: (h["distance_pixels"], h["depth"], h["string_id"],
                             h["segment_index"], h["point_index"], h["flat_index"]))
    return dict(candidates=hits[:max_hits], total_hits=len(hits), truncated=len(hits) > max_hits,
                pixel=list(requested), tolerance_pixels=tolerance,
                depth_reference="VIEW_RAY_ORIGIN_BEFORE_GEOMETRY_BOUNDS",
                ambiguous=len(hits) > 1)


def drag_vertex(rows, viewport, image_size, identity, end_pixel, *, constraint="VIEW_PLANE"):
    """Convert a view movement to a move_point input, keeping constrained axes exact."""
    points, size, _, horizontal, vertical, columns, project = _frame(rows, viewport, image_size)
    names = ("string_id", "segment_index", "point_index")
    if (not isinstance(identity, dict) or set(identity) != set(names)
            or any(type(identity[k]) is not int for k in names)):
        raise ValueError("Supply the exact integer String/Segment/Point identity")
    matches = [i for i, row in enumerate(rows) if all(row[k] == identity[k] for k in names)]
    if len(matches) != 1:
        raise ValueError("Vertex identity is ambiguous or absent")
    before = points[matches[0]]
    start = project(before)
    end = _pixel(end_pixel, size)
    displacement = tuple(e - s for e, s in zip(end, start))
    if math.hypot(*displacement) <= 1e-9:
        raise ValueError("Drag has zero screen movement")
    delta = [0., 0., 0.]
    if constraint == "VIEW_PLANE":
        delta = [h * 2 * displacement[0] / size[0] - v * 2 * displacement[1] / size[1]
                 for h, v in zip(horizontal, vertical)]
    elif constraint in {"X", "Y", "Z", "XY", "YZ", "XZ"}:
        axes = ["XYZ".index(axis) for axis in constraint]
        a = columns[axes[0]]
        aa = _dot(a, a)
        scale = max(_dot(column, column) for column in columns)
        if aa <= scale * 1e-12:
            raise ValueError("Constraint is edge-on; use another camera frame or explicit XYZ")
        if len(axes) == 1:
            delta[axes[0]] = _dot(a, displacement) / aa
        else:
            b = columns[axes[1]]
            bb, ab = _dot(b, b), _dot(a, b)
            determinant = aa * bb - ab * ab
            if bb <= scale * 1e-12 or determinant <= aa * bb * 1e-10:
                raise ValueError("Constraint plane is edge-on; use another camera frame or explicit XYZ")
            ad, bd = _dot(a, displacement), _dot(b, displacement)
            delta[axes[0]] = (bb * ad - ab * bd) / determinant
            delta[axes[1]] = (aa * bd - ab * ad) / determinant
    else:
        raise ValueError("Unknown view drag constraint")
    after = tuple(p + d if d != 0. else p for p, d in zip(before, delta))
    if not all(math.isfinite(v) for v in after + tuple(delta)) or after == before:
        raise ValueError("Drag displacement is zero or not finite")
    actual_end = project(after)
    return dict(change=dict(operation="move_point", **identity, **dict(zip("xyz", after))),
                before_xyz=list(before), after_xyz=list(after),
                delta_xyz=[a - b for a, b in zip(after, before)], constraint=constraint,
                start_pixel=start, end_pixel_requested=list(end), end_pixel_actual=actual_end,
                screen_residual_pixels=math.hypot(*(a - b for a, b in zip(actual_end, end))),
                coordinate_units="PROJECT_UNITS")
