"""Offline geometry and evidence checks for mine designs."""

from collections import defaultdict
from itertools import pairwise
from math import atan2, degrees, fsum, radians, tan

import numpy as np
from scipy.integrate import quad
from scipy.optimize import brentq
from shapely.geometry import LineString, Polygon
from shapely.strtree import STRtree

from .blast_evidence import audit_approved_blast_package
from .phase3_inputs import finite, identifier, index_rows, integer, positive, provenance, vector
from .solid_topology import mesh_arrays
from .stope_evaluation import evaluate_nsr_stopes
from .surface import _barycentric

__all__ = [
    "verify_pit_design", "solve_dump_lifts", "verify_underground_network", "evaluate_nsr_stopes",
    "audit_approved_blast_package",
]


def _angle_xy(start, end):
    delta = end[:2]-start[:2]
    if not np.any(delta):
        raise ValueError("A wall section must have a nonzero radial position")
    return degrees(atan2(*delta)) % 360.0


def _sector_limits(sectors):
    index_rows(sectors, "sector_id")
    intervals = []
    for row in sectors:
        start = finite(row["from_azimuth_deg"], "sector start", minimum=0, maximum=360)
        stop = finite(row["to_azimuth_deg"], "sector end", minimum=0, maximum=360)
        width = (stop-start) % 360 if (start, stop) != (0, 360) else 360
        if width == 0:
            raise ValueError("A geotechnical sector must cover a nonzero azimuth interval")
        limits = dict(sector_id=row["sector_id"],
                      max_slope_deg=finite(row["max_slope_deg"], "maximum slope", minimum=0, maximum=90),
                      min_berm_width_m=positive(row["min_berm_width_m"], "minimum berm width"),
                      max_bench_height_m=positive(row["max_bench_height_m"], "maximum bench height"))
        start %= 360
        intervals.append((start, min(360, start+width), limits))
        if start+width > 360:
            intervals.append((0, start+width-360, limits))
    intervals.sort(key=lambda row: row[:2])
    if any(one[1] > two[0] for one, two in pairwise(intervals)):
        raise ValueError("Geotechnical sector azimuths overlap")
    return intervals


def _circumradius(a, b, c):
    u, v = b[:2]-a[:2], c[:2]-b[:2]
    u_len, v_len = np.linalg.norm(u), np.linalg.norm(v)
    if not u_len or not v_len:
        return None
    cross = abs(u[0]*v[1]-u[1]*v[0])
    if cross <= 1e-12*u_len*v_len:
        return 0.0 if u @ v < 0 else None
    return float(u_len*v_len*np.linalg.norm(u+v)/(2*cross))


def _line_checks(points, max_grade_pct, min_turn_radius_m):
    if len(points) < 2:
        raise ValueError("A centreline requires at least two XYZ points")
    grades, radii, violations = [], [], []
    for i, (start, stop) in enumerate(pairwise(points)):
        delta = stop-start
        horizontal = float(np.linalg.norm(delta[:2]))
        if not np.any(delta):
            raise ValueError("Centreline contains a zero-length segment")
        grade = None if horizontal == 0 else 100*abs(float(delta[2]))/horizontal
        grades.append(grade)
        if max_grade_pct is not None and (grade is None or grade > max_grade_pct):
            violations.append(dict(check="grade_pct", segment_index=i, observed=grade, limit=max_grade_pct))
    for i in range(1, len(points)-1):
        radius = _circumradius(*points[i-1:i+2])
        if radius is not None:
            radii.append(dict(vertex_index=i, radius_m=radius))
            if min_turn_radius_m is not None and radius < min_turn_radius_m:
                violations.append(dict(check="turn_radius_m", vertex_index=i, observed=radius, limit=min_turn_radius_m))
    return dict(segment_grade_pct=grades, max_observed_grade_pct=max(grades) if None not in grades else None,
                turn_radii=radii, min_observed_turn_radius_m=min((r["radius_m"] for r in radii), default=None),
                violations=violations)


def _clip_segment_to_tin(start, end, polygons, faces, index, tolerance):
    direction = end[:2]-start[:2]
    length = float(np.linalg.norm(direction))
    if not length:
        raise ValueError("The pit rim contains a zero-length XY edge")
    edge = LineString([start[:2], end[:2]])
    spans = []
    largest_error = None
    for i in index.query(edge, predicate="intersects"):
        clipped = polygons[i].intersection(edge)
        coordinates = tuple(clipped.coords) if clipped.geom_type == "LineString" else ()
        if not coordinates:
            continue
        parameters = sorted(float((np.array(point)-start[:2]) @ direction / length**2)
                            for point in (coordinates[0], coordinates[-1]))
        spans.append(parameters)
        for t in parameters:
            point = start+t*(end-start)
            weights = _barycentric(point[:2], *faces[i])
            if weights is None:
                raise ValueError("Topography triangles must be nondegenerate in XY")
            residual = abs(float(np.asarray(weights) @ faces[i][:, 2]-point[2]))
            largest_error = residual if largest_error is None else max(largest_error, residual)
    uncovered = 0.0
    at = 0.0
    for low, high in sorted(spans):
        uncovered += max(0, low-at)
        at = max(at, high)
    uncovered = min(1.0, uncovered + max(0, 1-at)) * length
    return dict(uncovered_m=uncovered, max_z_error_m=largest_error,
                pass_check=uncovered <= tolerance and largest_error is not None and largest_error <= tolerance)


def verify_pit_design(wall_sections, geotechnical_sectors, roads, pit_rim, surface_dtm, *, pit_origin,
                      max_grade_pct, min_turn_radius_m, clip_tolerance_m=0.05):
    """Compare measured bench sections, centreline and full rim edges to their limits."""
    if not wall_sections or not geotechnical_sectors or not roads:
        raise ValueError("Supply wall, sector and road evidence")
    index_rows(wall_sections, "section_id")
    index_rows(roads, "road_id")
    origin = np.array(vector(pit_origin, "pit_origin"))
    tolerance = positive(clip_tolerance_m, "DTM clipping tolerance")
    max_grade = finite(max_grade_pct, "road grade limit", minimum=0)
    min_radius = positive(min_turn_radius_m, "minimum road turn radius")
    sectors = _sector_limits(geotechnical_sectors)
    walls = []
    for row in wall_sections:
        toe, crest, berm_edge = (np.array(vector(row[key], key)) for key in ("toe", "crest", "berm_edge"))
        azimuth = _angle_xy(origin, toe if np.any(toe[:2]-origin[:2]) else crest)
        constraints = next((limits for low, high, limits in sectors if low <= azimuth < high), None)
        outward = crest[:2]-toe[:2]
        horizontal = np.linalg.norm(outward)
        height = float(crest[2]-toe[2])
        slope = degrees(atan2(height, horizontal))
        if horizontal > 0:
            berm_vector = berm_edge[:2]-crest[:2]
            berm_width = float(berm_vector @ outward / horizontal)
        else:
            berm_width = float(np.linalg.norm(berm_edge[:2]-crest[:2]))
        violations = []
        if height <= 0 or berm_width < 0:
            violations.append("invalid_bench_section_geometry")
        if constraints is None:
            violations.append("no_geotechnical_sector")
        else:
            for name, passed in (
                ("slope_deg", slope <= constraints["max_slope_deg"]),
                ("berm_width_m", berm_width >= constraints["min_berm_width_m"]),
                ("bench_height_m", height <= constraints["max_bench_height_m"]),
            ):
                if not passed:
                    violations.append(name)
        walls.append(dict(section_id=row["section_id"], azimuth_deg=azimuth, constraints=constraints,
                          slope_deg=slope, berm_width_m=berm_width, bench_height_m=height, violations=violations))
    road_checks = [dict(road_id=row["road_id"],
                        **_line_checks(np.array([vector(point, "road point") for point in row["centerline"]]),
                                       max_grade, min_radius)) for row in roads]
    points, faces = mesh_arrays(surface_dtm["vertices"], surface_dtm["triangles"])
    faces = points[faces]
    footprints = [Polygon(triangle[:, :2]) for triangle in faces]
    if any(not polygon.is_valid or polygon.area == 0 for polygon in footprints):
        raise ValueError("Surface DTM must contain valid elevation triangles")
    tree = STRtree(footprints)
    rim = [np.array(vector(point, "pit rim point")) for point in pit_rim]
    if len(rim) > 1 and np.array_equal(rim[0], rim[-1]):
        rim.pop()
    if len(rim) < 3 or not Polygon([row[:2] for row in rim]).is_valid:
        raise ValueError("Pit rim must be a simple closed outline")
    clips = [dict(segment_index=i, **_clip_segment_to_tin(start, end, footprints, faces, tree, tolerance))
             for i, (start, end) in enumerate(pairwise([*rim, rim[0]]))]
    return dict(pass_check=not any(row["violations"] for row in (*walls, *road_checks))
                and all(row["pass_check"] for row in clips),
                wall_checks=walls, road_checks=road_checks, rim_clip_checks=clips,
                max_grade_pct=max_grade, min_turn_radius_m=min_radius, clip_tolerance_m=tolerance,
                road_radius_basis="horizontal three-point circumradius in supplied centreline",
                provenance=provenance("measured section, route and complete rim-to-surface intervals",
                                      wall_sections=wall_sections, sectors=geotechnical_sectors, roads=roads,
                                      pit_rim=pit_rim, surface_dtm=surface_dtm, pit_origin=pit_origin,
                                      max_grade_pct=max_grade, min_turn_radius_m=min_radius, tolerance=tolerance))


def solve_dump_lifts(base_polygon, target_volume_m3, lift_height_m, slope_deg, berm_width_m, *,
                     volume_tolerance_m3=0.01, max_lifts=1000):
    """Integrate 3D lift volume through successive inward surface offsets."""
    target = positive(target_volume_m3, "target volume")
    height = positive(lift_height_m, "lift height")
    slope = positive(slope_deg, "slope angle")
    if slope >= 90:
        raise ValueError("Slope angle must be less than 90 degrees from horizontal")
    berm = finite(berm_width_m, "berm width", minimum=0)
    tolerance = positive(volume_tolerance_m3, "volume tolerance")
    limit = integer(max_lifts, "max_lifts", minimum=1)
    exterior = base_polygon["exterior"] if isinstance(base_polygon, dict) else base_polygon
    holes = base_polygon.get("holes", []) if isinstance(base_polygon, dict) else []
    shape = Polygon([vector(point, "base XY", size=2) for point in exterior],
                    [[vector(point, "hole XY", size=2) for point in hole] for hole in holes])
    if not shape.is_valid or shape.area <= 0:
        raise ValueError("Dump base must be a valid positive-area polygon")
    taper = 1.0/tan(radians(slope))
    lifts = []
    attained = 0.0
    z = 0.0
    for i in range(limit):
        if shape.is_empty or target-attained <= tolerance and lifts:
            break

        def section(elevation):
            return shape.buffer(-taper*elevation, join_style="mitre") if elevation else shape

        def integral(h):
            return quad(lambda level: section(level).area, 0.0, h,
                        epsabs=tolerance/(16*max(1, i+1)**2), epsrel=1e-11, limit=160)

        top = height
        if section(top).is_empty:
            low = 0.0
            for _ in range(52):
                middle = (low+top)/2
                if section(middle).is_empty:
                    top = middle
                else:
                    low = middle
        capacity, error = integral(top)
        residual = target-attained
        if residual < capacity:
            xtol = min(top*1e-10, tolerance/(32*shape.area))
            top = brentq(lambda h: integral(h)[0]-residual, 0, top, xtol=xtol)
            capacity, error = integral(top)
        cap = section(top)
        next_shape = cap.buffer(-berm, join_style="mitre") if berm else cap
        lifts.append(dict(lift=i+1, base_z_m=z, top_z_m=z+top, height_m=top, base_area_m2=shape.area,
                          top_area_m2=cap.area, next_base_area_m2=next_shape.area, volume_m3=capacity,
                          integration_error_m3=error))
        attained = fsum(row["volume_m3"] for row in lifts)
        z += top
        shape = next_shape
    integrated_error = fsum(row["integration_error_m3"] for row in lifts)
    discrepancy = attained-target
    achieved = abs(discrepancy)+integrated_error <= tolerance
    status = "REACHED" if achieved else ("CAPACITY_SHORTFALL" if discrepancy < -tolerance else "PRECISION_NOT_MET")
    return dict(status=status, attained_volume_m3=attained, target_volume_m3=target, lift_count=len(lifts),
                lifts=lifts, volume_error_m3=discrepancy, integration_error_m3=integrated_error,
                volume_tolerance_m3=tolerance, capacity_limited=shape.is_empty, lift_limit_reached=len(lifts) == limit,
                provenance=provenance("area integration of inward mitred horizontal offsets",
                                      base_polygon=base_polygon, target_volume_m3=target, lift_height_m=height,
                                      slope_deg=slope, berm_width_m=berm, tolerance=tolerance, max_lifts=limit))


def verify_underground_network(nodes, segments, criteria, *, required_turns=()):
    """Check 3D endpoints, component connectivity, clearances and route geometry."""
    positions = {key: np.array(vector(row["xyz"], "network node"))
                 for key, row in index_rows(nodes, "node_id").items()}
    source = index_rows(segments, "segment_id")
    if not positions or not source:
        raise ValueError("Underground network needs nodes and connecting segments")
    adjacency = defaultdict(set)
    paths = {}
    checks = []
    for key, row in source.items():
        start, end = row["from_node"], row["to_node"]
        if start == end or start not in positions or end not in positions:
            raise ValueError("Segments must join two known, distinct nodes")
        path = np.array([vector(point, "segment xyz") for point in row["centerline"]]) if "centerline" in row else (
            np.stack((positions[start], positions[end]))
        )
        if len(path) < 2 or not np.array_equal(path[0], positions[start]) or not np.array_equal(path[-1], positions[end]):
            raise ValueError(f"Centreline endpoints do not match bound nodes for {key}")
        kind = identifier(row["kind"], "segment kind")
        rule = criteria[kind]
        grade, radius = rule["max_grade_pct"], rule["min_turn_radius_m"]
        grade = None if grade is None else finite(grade, "maximum grade", minimum=0)
        radius = None if radius is None else positive(radius, "minimum turning radius")
        clearance = dict(width_m=positive(row["width_m"], "segment width"),
                         height_m=positive(row["height_m"], "segment height"))
        metrics = _line_checks(path, grade, radius)
        for axis in clearance:
            limit = positive(rule[f"min_{axis}"], f"minimum {axis}")
            if clearance[axis] < limit:
                metrics["violations"].append(dict(check=f"clearance_{axis}", observed=clearance[axis], limit=limit))
        adjacency[start].add(end)
        adjacency[end].add(start)
        paths[key] = (start, end, path)
        checks.append(dict(segment_id=key, kind=kind, **clearance, **metrics))

    pending = set(positions)
    components = []
    for node in sorted(positions):
        if node not in pending:
            continue
        group = {node}
        stack = [node]
        while stack:
            new = adjacency[stack.pop()] - group
            stack.extend(new)
            group.update(new)
        components.append(sorted(group))
        pending.difference_update(group)
    turns = []
    for row in required_turns:
        node = row["node_id"]
        keys = row["segments"]
        if len(keys) != 2 or keys[0] == keys[1]:
            raise ValueError("Each turn joins two different segments")
        approaches = []
        for key in keys:
            start, end, path = paths[key]
            if node not in (start, end):
                raise ValueError("A turn must bind two segments at their shared node")
            approaches.append(path[1] if node == start else path[-2])
        minimum = positive(row["min_turn_radius_m"], "junction radius limit")
        if any(np.array_equal(point[:2], positions[node][:2]) for point in approaches):
            raise ValueError("A junction turn requires two nonvertical approach legs")
        measured = _circumradius(approaches[0], positions[node], approaches[1])
        turns.append(dict(node_id=node, segments=keys, radius_m=measured, minimum_m=minimum,
                          pass_check=measured is None or measured >= minimum))
    return dict(connected=len(components) == 1, components=components, segment_checks=checks, turn_checks=turns,
                pass_check=len(components) == 1 and not any(row["violations"] for row in checks)
                and all(row["pass_check"] for row in turns),
                turn_radius_basis="horizontal three-point circumradius in supplied centreline",
                provenance=provenance("endpoint graph and full centreline segments with per-kind limits",
                                      nodes=nodes, segments=segments, criteria=criteria, required_turns=required_turns))
