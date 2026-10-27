"""Convert a captured Surpac orthographic viewport into a world-space ray.

The result is a ray through the captured view, not a picked object. In
particular it does not account for other layers, clipping, or current view state.
"""
from __future__ import annotations

import itertools
import math


def _vector(value, length, label):
    if not isinstance(value, (tuple, list)) or len(value) != length:
        raise ValueError(f"{label} must contain {length} finite numbers")
    if any(isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(item)
           for item in value):
        raise ValueError(f"{label} must contain {length} finite numbers")
    return tuple(float(item) for item in value)


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def make_view_ray(viewport, pixel, bounds, image_size):
    """Make a ray from an unmodified capture and finite native mesh bounds.

    Pixel coordinates are zero-based in the saved image, with its origin at
    the upper left and each integer denoting the centre of a pixel. The ray
    starts just in front of the entire supplied bounding box. Only orthographic
    views with a geometrically consistent captured plane are currently handled.
    """
    if not isinstance(viewport, dict) or viewport.get("source") != "SURPAC_NATIVE_GIF_DUMP" \
            or viewport.get("working_directory_restored") is not True:
        raise ValueError("A completed native viewport capture is required")
    before = viewport.get("camera_before")
    after = viewport.get("camera_after")
    if not isinstance(before, dict) or before != after:
        raise ValueError("Capture camera changed or is missing")
    if before.get("projection") != "orthographic":
        raise ValueError("Only an orthographic capture has a verified plane-to-ray mapping")

    size = _vector(image_size, 2, "Image dimensions")
    native_size = _vector(before.get("pixel_size"), 2, "Viewport dimensions")
    if any(item <= 0 or not item.is_integer() for item in size) or size != native_size:
        raise ValueError("Image dimensions do not match the native viewport dimensions")
    px, py = _vector(pixel, 2, "Image pixel")
    if not (0 <= px < size[0] and 0 <= py < size[1]):
        raise ValueError("Image pixel lies outside the captured image")

    framing = before.get("framing")
    if not isinstance(framing, dict) or framing.get("coordinate_reference") != "SCL_VIEW_TO_WORLD_PLANE" \
            or framing.get("surface_intersection") is not False:
        raise ValueError("Capture must contain the native viewport plane")
    centre, left, right, bottom, top = (
        _vector(framing.get(name), 3, f"Viewport plane {name}")
        for name in ("center", "left", "right", "bottom", "top")
    )
    horizontal = tuple((r - l) / 2 for l, r in zip(left, right))
    vertical = tuple((t - b) / 2 for b, t in zip(bottom, top))
    span = max(math.hypot(*horizontal), math.hypot(*vertical))
    tolerance = max(1.0, span) * 1e-5 + max(abs(v) for v in centre) * 1e-12
    if span == 0 or any(abs((l + r) / 2 - c) > tolerance for l, r, c in zip(left, right, centre)) \
            or any(abs((b + t) / 2 - c) > tolerance for b, t, c in zip(bottom, top, centre)):
        raise ValueError("Captured viewport plane framing is inconsistent")

    camera = _vector(before.get("camera"), 3, "Camera")
    target = _vector(before.get("target"), 3, "Camera target")
    displacement = tuple(t - c for c, t in zip(camera, target))
    magnitude = math.hypot(*displacement)
    if not math.isfinite(magnitude) or magnitude == 0:
        raise ValueError("Capture camera direction is invalid")
    direction = tuple(v / magnitude for v in displacement)
    normal = (horizontal[1] * vertical[2] - horizontal[2] * vertical[1],
              horizontal[2] * vertical[0] - horizontal[0] * vertical[2],
              horizontal[0] * vertical[1] - horizontal[1] * vertical[0])
    normal_length = math.hypot(*normal)
    if not math.isfinite(normal_length) or normal_length == 0 \
            or abs(_dot(normal, direction)) / normal_length < 1 - 1e-5:
        raise ValueError("Camera direction is inconsistent with the captured viewport plane")

    if not isinstance(bounds, dict) or set(bounds) != {"x", "y", "z"}:
        raise ValueError("Finite mesh bounds are required")
    box = [_vector(bounds[axis], 2, f"Mesh {axis} bounds") for axis in "xyz"]
    if any(low > high for low, high in box):
        raise ValueError("Mesh bounds minima must not exceed maxima")
    vx = 2 * ((px + 0.5) / size[0]) - 1
    vy = 1 - 2 * ((py + 0.5) / size[1])
    point = tuple(c + vx * h + vy * v for c, h, v in zip(centre, horizontal, vertical))
    front = min(_dot(tuple(c - p for c, p in zip(corner, point)), direction)
                for corner in itertools.product(*box))
    extent = math.hypot(*(high - low for low, high in box))
    margin = max(1e-6, extent * 1e-8, *(8 * math.ulp(value) for value in point))
    origin = tuple(p + (front - margin) * d for p, d in zip(point, direction))
    if not all(math.isfinite(v) for v in origin):
        raise ValueError("Computed view ray is not finite")
    return {"origin": list(origin), "direction": list(direction),
            "viewport_coordinates": [vx, vy], "plane_point": list(point),
            "source": "orthographic_viewport_snapshot", "surface_intersection": False,
            "origin_reference": "BEFORE_MESH_BOUNDS_NOT_CAMERA"}
