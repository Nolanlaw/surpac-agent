"""Generate drillhole geometry and compare it with measured XYZ endpoints."""

from collections.abc import Mapping
import math

from .diagnostics import OperationRejected
from .phase3_inputs import finite, identifier, index_rows, integer, positive, vector


_ENERGETIC_TERMS = (
    "explosive", "energetic", "blast", "charge", "detonat", "primer", "delay", "timing", "initiat",
    "powderfactor", "booster", "anfo", "emulsion", "stemming", "firing",
    "爆破", "炸药", "装药", "雷管", "起爆", "微差", "延期", "单耗", "导爆",
)


def reject_explosive_geometry_inputs(arguments):
    """Apply the same key guard to direct Python and MCP calls."""
    pending = [arguments]
    while pending:
        value = pending.pop()
        if isinstance(value, Mapping):
            for key, field in value.items():
                normalized = "".join(char for char in str(key).casefold() if char.isalnum())
                if any(term in normalized for term in _ENERGETIC_TERMS):
                    raise OperationRejected(
                        "SURPAC_E403_EXPLOSIVE_DESIGN_PROHIBITED",
                        "A licensed blasting engineer handles energetic loading and initiation in L3_SUPERVISED_UI. "
                        "Use the read-only blast.audit_approved@1 to audit the approved package.",
                    )
                if isinstance(field, (Mapping, list, tuple)):
                    pending.append(field)
        elif isinstance(value, (list, tuple)):
            pending.extend(item for item in value if isinstance(item, (Mapping, list, tuple)))


def _sin_cos(degrees):
    angle = degrees % 360
    cardinal = {0: (0.0, 1.0), 90: (1.0, 0.0), 180: (0.0, -1.0), 270: (-1.0, 0.0)}
    if angle in cardinal:
        return cardinal[angle]
    radians = math.radians(angle)
    return math.sin(radians), math.cos(radians)


def _step_count(span, step):
    # Include an endpoint lost to one unit of rounding in the division.
    return 0 if span < 0 else math.floor(math.nextafter(span / step, math.inf)) + 1


def _surface_elevation(vertices, triangles):
    from shapely.geometry import Point, Polygon
    from shapely.strtree import STRtree

    from .solid_topology import mesh_arrays
    from .surface import _barycentric

    points, indices = mesh_arrays(vertices, triangles)
    faces = points[indices]
    outlines = [Polygon(face[:, :2]) for face in faces]
    if any(not outline.is_valid or outline.area <= 0 for outline in outlines):
        raise ValueError("Surface DTM requires nondegenerate XY triangles")
    index = STRtree(outlines)

    def elevation(x, y):
        heights = []
        for face_index in sorted(index.query(Point(x, y), predicate="intersects")):
            face = faces[face_index]
            weights = _barycentric((x, y), *face)
            if weights is None:
                raise ValueError("Surface DTM triangle cannot be interpolated")
            heights.append(math.fsum(weight * float(vertex[2]) for weight, vertex in zip(weights, face)))
        if not heights:
            raise ValueError("A drill collar falls outside the surface DTM")
        if not all(math.isclose(height, heights[0], rel_tol=1e-12, abs_tol=1e-9) for height in heights):
            raise ValueError("Surface DTM gives conflicting elevations at a drill collar")
        return finite(heights[0], "DTM collar elevation")

    return elevation


def _bench_grid(*, polygon_xy, row_spacing_m, hole_spacing_m, bench_toe_z, hole_prefix,
                bench_top_z=None, surface_dtm=None, pattern="rectangular", bearing_deg=0,
                subdrill_m=0, dip_deg=-90, azimuth_deg=0):
    from shapely.geometry import MultiLineString, Point, Polygon
    from shapely.prepared import prep

    shape = polygon_xy
    if not isinstance(shape, Polygon):
        exterior = shape["exterior"] if isinstance(shape, Mapping) else shape
        interiors = shape.get("holes", ()) if isinstance(shape, Mapping) else ()
        shape = Polygon([vector(point, "polygon exterior XY", size=2) for point in exterior],
                        [[vector(point, "polygon hole XY", size=2) for point in ring] for ring in interiors])
    if not shape.is_valid or shape.has_z or not math.isfinite(shape.area) or shape.area <= 0:
        raise ValueError("Use a valid positive-area XY polygon")
    if pattern not in ("rectangular", "staggered"):
        raise ValueError("Choose a rectangular or staggered grid")
    if (bench_top_z is None) == (surface_dtm is None):
        raise ValueError("Supply exactly one collar elevation source")
    row_step, hole_step = positive(row_spacing_m, "row_spacing_m"), positive(hole_spacing_m, "hole_spacing_m")
    toe_reference = finite(bench_toe_z, "bench_toe_z")
    target_z = finite(toe_reference - finite(subdrill_m, "subdrill_m", minimum=0), "target elevation")
    dip = finite(dip_deg, "dip_deg", minimum=-90, maximum=-10)
    azimuth = finite(azimuth_deg, "azimuth_deg") % 360
    down, horizontal = _sin_cos(-dip)
    hole_x, hole_y = _sin_cos(azimuth)
    east, north = _sin_cos(finite(bearing_deg, "bearing_deg"))

    height = _surface_elevation(**surface_dtm) if surface_dtm is not None else None
    top = finite(bench_top_z, "bench_top_z") if height is None else None
    collar_source = "constant_elevation" if height is None else "surface_dtm"
    if top is not None and toe_reference >= top:
        raise ValueError("bench_toe_z must be below the collar elevation")
    polygon = prep(shape)
    exclusion_edges = prep(MultiLineString(shape.interiors)) if shape.interiors else None

    # Rows run along the bearing, ordered from left to right in the row frame.
    x0, y0 = shape.exterior.coords[0]
    along, across = zip(*[((x - x0) * east + (y - y0) * north, (x - x0) * north - (y - y0) * east)
                         for x, y in shape.exterior.coords])
    min_along, max_along, min_across, max_across = min(along), max(along), min(across), max(across)
    holes = []
    for row in range(_step_count(max_across - min_across, row_step)):
        v = min(max_across, min_across + row * row_step)
        start = min_along + (hole_step / 2 if pattern == "staggered" and row % 2 else 0)
        for col in range(_step_count(max_along - start, hole_step)):
            u = min(max_along, start + col * hole_step)
            x, y = x0 + east * u + north * v, y0 + north * u - east * v
            point = Point(x, y)
            if not polygon.covers(point) or (exclusion_edges is not None and exclusion_edges.covers(point)):
                continue
            collar_z = top if height is None else height(x, y)
            if toe_reference >= collar_z:
                raise ValueError("bench_toe_z must be below each collar elevation")
            depth = finite(collar_z - target_z, "vertical depth")
            length = finite(depth / down, "geometric length")
            run = length * horizontal
            toe = vector((x + hole_x * run, y + hole_y * run, target_z), "toe_xyz")
            holes.append(dict(hole_id=f"{hole_prefix}-R{row + 1:03d}-C{col + 1:03d}", row_index=row, col_index=col,
                              collar_xyz=(x, y, collar_z), toe_xyz=toe, azimuth_deg=azimuth, dip_deg=dip,
                              geometric_length_m=length, vertical_depth_m=depth, collar_source=collar_source))
    return holes, dict(polygon_area_m2=shape.area, bounding_box=shape.bounds)


def _ring_fan(*, pivot_xyz, ring_azimuth_deg, start_angle_deg, end_angle_deg, hole_prefix,
              angle_step_deg=None, hole_count=None, target_radius_m=None, target_lengths_m=None):
    pivot = vector(pivot_xyz, "pivot_xyz")
    strike = (finite(ring_azimuth_deg, "ring_azimuth_deg") % 360 + 90) % 360
    east, north = _sin_cos(strike)
    start, end = finite(start_angle_deg, "start_angle_deg"), finite(end_angle_deg, "end_angle_deg")
    span = finite(end - start, "fan angle span", minimum=0)
    if (angle_step_deg is None) == (hole_count is None):
        raise ValueError("Supply exactly one of angle_step_deg or hole_count")
    if angle_step_deg is not None:
        step = positive(angle_step_deg, "angle_step_deg")
        count = _step_count(span, step)
    else:
        count = integer(hole_count, "hole_count", minimum=1)
        if count > 1 and span == 0:
            raise ValueError("Multiple fan holes require a nonzero angular span")
        step = span / (count - 1) if count > 1 else 0
    if (target_radius_m is None) == (target_lengths_m is None):
        raise ValueError("Supply exactly one of target_radius_m or target_lengths_m")
    radii = (vector(target_lengths_m, "target_lengths_m", size=count, check=positive)
             if target_lengths_m is not None else None)
    radius = positive(target_radius_m, "target_radius_m") if radii is None else None
    holes = []
    for col in range(count):
        angle = end if hole_count is not None and count > 1 and col == count - 1 else min(end, start + col * step)
        up, horizontal = _sin_cos(angle)
        length = radius if radii is None else radii[col]
        reach = length * horizontal
        toe = vector((pivot[0] + east * reach, pivot[1] + north * reach, pivot[2] + length * up), "toe_xyz")
        if toe == pivot:
            raise ValueError("The target length is too small to resolve at the pivot coordinates")
        holes.append(dict(hole_id=f"{hole_prefix}-{col + 1:03d}", row_index=0, col_index=col,
                          collar_xyz=pivot, toe_xyz=toe, angle_deg=angle,
                          azimuth_deg=(strike + (180 if horizontal < 0 else 0)) % 360,
                          dip_deg=math.degrees(math.atan2(up, abs(horizontal))), geometric_length_m=length,
                          vertical_depth_m=abs(toe[2] - pivot[2]), collar_source="pivot"))
    return holes, {}


def _deviation_summary(values):
    if not values:
        return None, None
    maximum = max(values)
    rms = maximum * math.sqrt(math.fsum((value / maximum) ** 2 for value in values) / len(values)) if maximum else 0.0
    return rms, maximum


def _survey_qa(holes, surveyed_holes, collar_tolerance_m, toe_tolerance_m):
    surveyed = index_rows(surveyed_holes, "hole_id")
    endpoints = ("collar", "toe")
    tolerances = {key: finite(value, f"{key}_tolerance_m", minimum=0) if value is not None else None
                  for key, value in zip(endpoints, (collar_tolerance_m, toe_tolerance_m))}
    observations = {hole_id: {key: vector(row[f"{key}_xyz"], f"surveyed {key}_xyz")
                              for key in endpoints if row.get(f"{key}_xyz") is not None}
                    for hole_id, row in surveyed.items()}
    design_ids = {hole["hole_id"] for hole in holes}
    rows, exceeded = [], []
    missing = {key: [] for key in endpoints}
    distances = {key: [] for key in endpoints}
    for hole in holes:
        hole_id = hole["hole_id"]
        row = dict(hole_id=hole_id)
        observed = observations.get(hole_id, {})
        failed = []
        for key in endpoints:
            distance = None
            if key in observed:
                distance = finite(math.dist(hole[f"{key}_xyz"], observed[key]), f"{key} deviation")
                distances[key].append(distance)
                if tolerances[key] is not None and distance > tolerances[key]:
                    failed.append(key)
            else:
                missing[key].append(hole_id)
            row[f"{key}_deviation_m"] = distance
        if failed:
            exceeded.append(dict(hole_id=hole_id, endpoints=failed))
        rows.append(row)
    collar_rms, collar_max = _deviation_summary(distances["collar"])
    toe_rms, toe_max = _deviation_summary(distances["toe"])
    return dict(per_hole=rows, collar_rms_m=collar_rms, toe_rms_m=toe_rms,
                max_collar_deviation_m=collar_max, max_toe_deviation_m=toe_max,
                collar_tolerance_m=tolerances["collar"], toe_tolerance_m=tolerances["toe"],
                over_tolerance=exceeded, missing_hole_ids=sorted(design_ids - observations.keys()),
                missing_collar_hole_ids=missing["collar"], missing_toe_hole_ids=missing["toe"],
                unmatched_survey_hole_ids=sorted(observations.keys() - design_ids))


def design_drill_pattern_geometry(*, mode, hole_prefix="DH", surveyed_holes=None,
                                  collar_tolerance_m=None, toe_tolerance_m=None, **geometry):
    """Use metre XYZ. Fan angles are measured upward from the normal's right-hand strike."""
    reject_explosive_geometry_inputs({**geometry, "surveyed_holes": surveyed_holes})
    hole_prefix = identifier(hole_prefix, "hole_prefix")
    if mode == "bench_grid":
        holes, summary = _bench_grid(hole_prefix=hole_prefix, **geometry)
    elif mode == "ring_fan":
        holes, summary = _ring_fan(hole_prefix=hole_prefix, **geometry)
    else:
        raise ValueError("Choose bench_grid or ring_fan")
    result = dict(mode=mode, holes=holes, hole_count=len(holes),
                  total_geometric_drilling_m=math.fsum(hole["geometric_length_m"] for hole in holes), **summary)
    if surveyed_holes is not None:
        result["survey_qa"] = _survey_qa(holes, surveyed_holes, collar_tolerance_m, toe_tolerance_m)
    elif collar_tolerance_m is not None or toe_tolerance_m is not None:
        raise ValueError("Supply surveyed_holes to apply survey tolerances")
    return result
