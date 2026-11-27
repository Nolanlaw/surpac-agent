"""Numerical metamorphic checks for explicitly defined mining supports."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from itertools import product
from math import cos, fsum, isclose, isfinite, prod, radians, sin

import numpy as np
from shapely.geometry import LineString, Polygon
from shapely.ops import polygonize, unary_union

from .block_reporting import calculate_block_report
from .geostat_advanced import compute_qkna
from .phase3_inputs import finite, positive, vector
from .solid_topology import inspect_solid_topology, mesh_arrays, point_inside_solid


class RelationViolation(AssertionError):
    """The measured outputs violate a relation on the declared domain."""


def _require(condition, message):
    if not condition:
        raise RelationViolation(message)


def _close(actual, expected, atol, label, *, rtol=1e-9):
    _require(isfinite(actual) and isfinite(expected) and isclose(actual, expected, rel_tol=rtol, abs_tol=atol),
             f"{label}: observed {actual!r}, expected {expected!r}")


@dataclass(frozen=True)
class RigidTransform:
    """Right-handed rotation about global Z, followed by an XYZ translation."""

    angle_deg: float
    translation_m: tuple[float, float, float]

    def __post_init__(self):
        object.__setattr__(self, "angle_deg", finite(self.angle_deg, "rotation"))
        object.__setattr__(self, "translation_m", vector(self.translation_m, "translation"))

    def direction(self, xyz):
        x, y, z = vector(xyz, "direction")
        angle = radians(self.angle_deg)
        return cos(angle)*x - sin(angle)*y, sin(angle)*x + cos(angle)*y, z

    def point(self, xyz):
        return tuple(a + b for a, b in zip(self.direction(xyz), self.translation_m))

    def azimuth(self, clockwise_from_north):
        return (finite(clockwise_from_north, "azimuth") - self.angle_deg) % 360

    def surpac_rotation(self, angles):
        bearing, plunge, dip = vector(angles, "Surpac Z-X-Y rotation")
        return self.azimuth(bearing), plunge, dip


def _rigid_fixture(model, transform):
    holes = []
    for hole in model["drillholes"]:
        collar = hole["collar"]
        xyz = transform.point([collar[k] for k in "xyz"])
        surveys = [dict(row, azimuth=transform.azimuth(row["azimuth"])) for row in hole["surveys"]]
        holes.append(dict(hole, collar=dict(collar, **dict(zip("xyz", xyz))), surveys=surveys))
    mesh = model["mesh"]
    blocks = [dict(block, center=transform.point(block["center"]),
                   axes=[transform.direction(axis) for axis in block["axes"]])
              for block in model["blocks"]]
    search = dict(model["search"], rotation_deg=transform.surpac_rotation(model["search"]["rotation_deg"]))
    constraints = [dict(plane, origin=transform.point(plane["origin"]),
                        normal=transform.direction(plane["normal"])) for plane in model["constraints"]]
    return dict(model, drillholes=holes, mesh=dict(mesh, vertices=[transform.point(v) for v in mesh["vertices"]]),
                blocks=blocks, search=search, constraints=constraints)


def check_rigid_invariance(model, transform, measure, *, volume_atol_m3=1e-8, metal_atol=1e-8,
                           grade_atol=1e-9):
    """MR-1. Re-evaluate the same ore inventory, including its support and search.

    The measurement callback returns volume_m3, metal, grade_quantiles and
    selected_ids. Grade units and the quantile definition are fixed for the pair.
    Direction vectors and local axes are rotated without translation.
    """
    before = measure(model)
    after = measure(_rigid_fixture(model, transform))
    selected = tuple(before["selected_ids"])
    _require(bool(selected) and len(set(selected)) == len(selected)
             and set(selected) == set(after["selected_ids"]) and len(selected) == len(after["selected_ids"]),
             "Rigid transform changed the selected support")
    _close(after["volume_m3"], positive(before["volume_m3"], "ore volume"),
           positive(volume_atol_m3, "volume tolerance"), "rigid volume")
    _close(after["metal"], finite(before["metal"], "metal", minimum=0),
           positive(metal_atol, "metal tolerance"), "rigid metal")
    _require(bool(before["grade_quantiles"]) and before["grade_quantiles"].keys() == after["grade_quantiles"].keys(),
             "A fixed, nonempty set of grade quantiles is required")
    for quantile, grade in before["grade_quantiles"].items():
        _close(after["grade_quantiles"][quantile], grade, positive(grade_atol, "grade tolerance"),
               f"grade quantile {quantile}")
    return before, after


def check_kriging_scaling(samples, block, variogram, neighborhoods, factor, *, solve=compute_qkna):
    """MR-2. Scale exact grades by c and every covariance contribution by c²."""
    factor = positive(factor, "grade scale")
    variance_factor = positive(factor*factor, "variance scale")
    scaled_samples = [dict(row, grade=finite(row["grade"], "grade")*factor) for row in samples]
    scaled_model = dict(variogram, nugget=variogram["nugget"]*variance_factor)
    if variogram["model"] == "nested_spherical":
        scaled_model["structures"] = [dict(term, partial_sill=term["partial_sill"]*variance_factor)
                                      for term in variogram["structures"]]
    else:
        scaled_model["partial_sill"] *= variance_factor
    before = solve(samples, block, variogram, neighborhoods)
    after = solve(scaled_samples, block, scaled_model, neighborhoods)
    expected_ids = {search["candidate_id"] for search in neighborhoods}
    first = {row["candidate_id"]: row for row in before["candidates"]}
    second = {row["candidate_id"]: row for row in after["candidates"]}
    _require(bool(expected_ids) and first.keys() == second.keys() == expected_ids
             and len(first) == len(before["candidates"]) == len(after["candidates"]),
             "The kriging search candidates changed")
    checked = 0
    for candidate in first:
        base, scaled = first[candidate], second[candidate]
        _require(base["status"] == scaled["status"] and set(base["sample_ids"]) == set(scaled["sample_ids"]),
                 f"{candidate}: solver disposition or fixed neighborhood changed")
        if base["status"] != "ESTIMATED":
            continue
        checked += 1
        for key, scale in (("estimate", factor), ("sigma_ok2", variance_factor), ("sigma_b2", variance_factor)):
            _close(scaled[key], base[key]*scale, 1e-12*scale, f"{candidate}: {key}")
        weights = dict(zip(base["sample_ids"], base["weights"], strict=True))
        new_weights = dict(zip(scaled["sample_ids"], scaled["weights"], strict=True))
        _require(len(weights) == len(base["sample_ids"]) == len(scaled["sample_ids"]),
                 f"{candidate}: duplicate sample in the fixed neighborhood")
        _close(fsum(weights.values()), 1, 1e-11, f"{candidate}: OK unit mass", rtol=0)
        for sample_id in weights:
            _close(new_weights[sample_id], weights[sample_id], 1e-11, f"{candidate}: weight for {sample_id}")
    _require(checked > 0, "At least one nonsingular, fully estimated candidate is required")
    return before, after


def _plane_basis(origin, normal):
    origin = np.array(vector(origin, "plane origin"), dtype=float)
    normal = np.array(vector(normal, "plane normal"), dtype=float)
    normal /= positive(float(np.linalg.norm(normal)), "plane normal length")
    axis = np.eye(3)[np.argmin(np.abs(normal))]
    u = np.cross(normal, axis)
    u /= np.linalg.norm(u)
    basis = np.stack((u, np.cross(normal, u)), axis=1)
    return origin, normal, basis


def _source_section(faces, origin, normal, basis, tolerance):
    """Build the material section from triangle/plane intersections and winding."""
    local = faces - origin
    segments = []
    for face in local:
        distances = face @ normal
        on = np.abs(distances) <= tolerance
        if np.all(on):
            raise ValueError("The cut plane must not coincide with a source triangle")
        points = [p for p, hit in zip(face, on) if hit]
        for i, j in ((0, 1), (1, 2), (2, 0)):
            if not (on[i] or on[j]) and distances[i]*distances[j] < 0:
                # Canonical edge direction gives the same point from either face.
                a, b = sorted((i, j), key=lambda index: tuple(face[index]))
                t = distances[a]/(distances[a] - distances[b])
                points.append(face[a] + t*(face[b] - face[a]))
        if len(points) == 2:
            xy = np.asarray(points) @ basis
            # Snap to one metric lattice before polygonizing independently meshed caps.
            xy = np.rint(xy/tolerance)*tolerance
            if not np.array_equal(xy[0], xy[1]):
                segments.append(LineString(xy))
    cells = []
    for poly in polygonize(unary_union(segments)):
        xy = np.array(poly.representative_point().coords[0])
        if point_inside_solid(origin + basis @ xy, faces):
            cells.append(poly)
    return unary_union(cells)


def _halfspace_volume(source_faces, normal, sign):
    """Integrate the clipped oriented source boundary about the cut origin."""
    contributions = []
    for face, distances in zip(source_faces, sign * (source_faces @ normal)):
        polygon = []
        for i, j in ((0, 1), (1, 2), (2, 0)):
            start, end = distances[i], distances[j]
            if start >= 0:
                polygon.append(face[i])
            if (start < 0 < end) or (end < 0 < start):
                polygon.append(face[i] + (face[j] - face[i]) * (start / (start - end)))
        # Cap triangles have zero tetrahedral volume about an origin on the plane.
        for b, c in zip(polygon[1:], polygon[2:]):
            contributions.append(float(np.dot(polygon[0], np.cross(b, c))) / 6)
    return fsum(contributions)


def check_plane_partition(original, negative, positive_side, *, origin, normal, length_atol_m=1e-9,
                          area_atol_m2=1e-7, volume_atol_m3=1e-8):
    """MR-3. Validate supplied output meshes on both sides of a proper plane cut.

    Meshes have oriented indexed triangles. The plane may cross vertices or
    edges. A plane coincident with a source face makes cap attribution ambiguous
    and is outside the test domain. Resolve features above the stated tolerance.
    """
    tolerance = positive(length_atol_m, "length tolerance")
    area_atol_m2 = positive(area_atol_m2, "area tolerance")
    volume_atol_m3 = positive(volume_atol_m3, "volume tolerance")
    origin, normal, basis = _plane_basis(origin, normal)
    meshes = (original, negative, positive_side)
    reports = [inspect_solid_topology(**mesh, tolerance_m=tolerance) for mesh in meshes]
    for name, report in zip(("source", "negative", "positive"), reports):
        _require(report["valid"] and report["signed_volume_m3"] > 0, f"{name}: invalid oriented solid")
        for shell in report["shells"]:
            if shell["genus"] == 0:
                _require(shell["euler_characteristic"] == 2, f"{name}: invalid genus-zero shell")
            else:
                _require(shell["genus"] > 0 and shell["euler_characteristic"] == 2 - 2*shell["genus"],
                         f"{name}: invalid higher-genus shell")
            _require(shell["orientation_matches_nesting"], f"{name}: wrong shell/cavity orientation")
    xyz, tri = mesh_arrays(original["vertices"], original["triangles"])
    source_faces = xyz[tri]
    section = _source_section(source_faces, origin, normal, basis, tolerance)
    _require(section.area > area_atol_m2, "A proper cut requires a positive material cross-section")
    for sign, mesh, report in zip((-1, 1), meshes[1:], reports[1:], strict=True):
        xyz, tri = mesh_arrays(mesh["vertices"], mesh["triangles"])
        xyz = xyz - origin
        distance = xyz @ normal
        _require(np.min(sign*distance[tri]) >= -tolerance, "A partition crosses the cut plane")
        cut = xyz[tri[np.all(np.abs(distance[tri]) <= tolerance, axis=1)]]
        winding = np.cross(cut[:, 1]-cut[:, 0], cut[:, 2]-cut[:, 0]) @ normal
        _require(len(cut) and np.all(-sign*winding > 0), "Cut triangles are missing or oriented inward")
        projected = [Polygon(np.rint((face @ basis)/tolerance)*tolerance) for face in cut]
        cap = unary_union(projected)
        _close(fsum(poly.area for poly in projected), cap.area, area_atol_m2, "overlapping cap faces", rtol=0)
        _close(cap.symmetric_difference(section).area, 0, area_atol_m2, "cut cap differs from material section", rtol=0)
        _close(report["signed_volume_m3"], _halfspace_volume(source_faces - origin, normal, sign),
               volume_atol_m3, "half-space signed volume", rtol=0)
    _close(fsum(row["signed_volume_m3"] for row in reports[1:]), reports[0]["signed_volume_m3"],
           volume_atol_m3, "additive signed volume", rtol=0)
    return reports


def _intervals(rows, keys, start, end):
    grouped = defaultdict(list)
    for row in rows:
        low, high = finite(row[start], start, minimum=0), positive(row[end], end)
        if high <= low:
            raise ValueError("Intervals require strictly increasing depths")
        grouped[tuple(row[key] for key in keys)].append((low, high, row))
    for entries in grouped.values():
        entries.sort(key=lambda item: item[:2])
        if any(a[1] > b[0] for a, b in zip(entries, entries[1:])):
            raise ValueError("Overlapping depth intervals make support ambiguous")
    return grouped


def _interval_mass(assays, start, end, cap):
    lengths, raw, capped = [], [], []
    for a, b, row in assays:
        overlap = min(b, end) - max(a, start)
        if overlap <= 0 or row["grade"] is None:
            continue
        grade = finite(row["grade"], "assay grade", minimum=0)
        lengths.append(overlap)
        raw.append(overlap*grade)
        capped.append(overlap*(grade if cap is None else min(grade, cap)))
    return fsum(lengths), fsum(raw), fsum(capped)


def check_composite_conservation(assays, domains, composites, tails=(), *, cap=None, length_atol_m=1e-9,
                                 metal_atol=1e-9):
    """MR-4. Reconcile disjoint in-domain composites and explicit omitted tails.

    The assay grade is numeric or None. Gaps contribute missing length and no
    grade. Tails have an interval ending at the hard domain endpoint. Output
    length_m denotes covered assay length within the reported interval.
    """
    length_atol_m = positive(length_atol_m, "length tolerance")
    metal_atol = positive(metal_atol, "metal tolerance")
    cap = None if cap is None else finite(cap, "grade cap", minimum=0)
    assay_rows = _intervals(assays, ("hole_id",), "from_m", "to_m")
    hard_domains = _intervals(domains, ("hole_id",), "from_m", "to_m")
    ledger = {}
    outputs = _intervals([*(dict(row, is_tail=False) for row in composites),
                          *(dict(row, is_tail=True) for row in tails)],
                         ("hole_id", "domain"), "from_m", "to_m")
    for hole, windows in hard_domains.items():
        for start, end, domain in windows:
            key = (*hole, domain["domain"])
            if key in ledger:
                raise ValueError("Each hole/domain pair requires one contiguous hard interval")
            source = assay_rows.get(hole, ())
            eligible, raw_metal, capped_metal = _interval_mass(source, start, end, cap)
            lengths, metals, tail_lengths, tail_metals = [], [], [], []
            for low, high, row in outputs.get(key, ()):
                _require(start <= low and high <= end, f"{key}: output crossed a hard domain boundary")
                covered, _, expected = _interval_mass(source, low, high, cap)
                if row["is_tail"]:
                    _close(high, end, length_atol_m, f"{key}: tail endpoint", rtol=0)
                    tail_lengths.append(covered)
                    tail_metals.append(expected)
                else:
                    length = positive(row["length_m"], "composite length")
                    metal = length*finite(row["grade"], "composite grade", minimum=0)
                    _close(length, covered, length_atol_m, f"{key}: composite effective length")
                    _close(metal, expected, metal_atol, f"{key}: composite effective metal")
                    lengths.append(length)
                    metals.append(metal)
            _close(fsum(lengths + tail_lengths), eligible, length_atol_m, f"{key}: eligible length")
            _close(fsum(metals + tail_metals), capped_metal, metal_atol, f"{key}: capped metal")
            ledger[key] = dict(eligible_m=eligible, missing_m=end-start-eligible,
                               composite_m=fsum(lengths), tail_m=fsum(tail_lengths), raw_metal=raw_metal,
                               cap_loss=raw_metal-capped_metal, composite_metal=fsum(metals),
                               tail_metal=fsum(tail_metals))
    _require(bool(ledger) and outputs.keys() <= ledger.keys(), "Output references an undeclared hard domain")
    return ledger


def check_density_scaling(cells_by_domain, density_map, factor, *, cutoffs, grade_unit, solve=calculate_block_report):
    """MR-5. Keep cutoffs and geometry fixed while scaling verified densities."""
    from .block_reporting import cell_key

    factor = positive(factor, "density scale")
    source_keys = {cell_key(row) for cells in cells_by_domain.values() for row in cells}
    if not cells_by_domain or not density_map or not density_map.keys() <= source_keys:
        raise ValueError("Density scaling requires verified density records on the fixed blocks")
    before, after = {}, {}
    for domain, cells in cells_by_domain.items():
        keys = {cell_key(row) for row in cells}
        known = {key: (positive(value, "bulk density"), source)
                 for key, (value, source) in density_map.items() if key in keys}
        scaled = {key: (positive(value*factor, "scaled bulk density"), source)
                  for key, (value, source) in known.items()}
        before[domain] = solve(cells, cutoffs, grade_unit, known or None)["cutoff_rows"]
        after[domain] = solve(cells, cutoffs, grade_unit, scaled or None)["cutoff_rows"]
        _require(len(before[domain]) == len(cutoffs) == len(after[domain]), "Cutoff inventory changed")
        for cutoff, base, changed in zip(sorted(map(float, cutoffs)), before[domain], after[domain], strict=True):
            for name in ("cutoff", "selected_cells", "known_density_cells", "tonnes_status"):
                _require(base[name] == changed[name], f"{domain}: {name} changed")
            selected = {cell_key(row): float(row["ore_fraction"]) for row in cells
                        if float(row["grade"]) >= cutoff and float(row["ore_fraction"]) > 0}
            covered = selected.keys() & known.keys()
            _require((base["cutoff"], base["selected_cells"], base["known_density_cells"])
                     == (cutoff, len(selected), len(covered)), f"{domain}: incorrect fixed cutoff inventory")
            _close(changed["volume_m3"], base["volume_m3"], 1e-9, f"{domain}: fixed volume")
            if not known or len(covered) < len(selected):
                _require(all(row[key] is None for row in (base, changed)
                             for key in ("tonnes", "mass_weighted_grade", "contained_metal_tonnes")),
                         f"{domain}: unverified density was reported as complete")
            else:
                _require(base["tonnes"] is not None and changed["tonnes"] is not None,
                         f"{domain}: complete density support requires total tonnes")
                mass = fsum(prod(key[3:]) * min(selected[key], 1) * known[key][0] for key in covered)
                _close(base["tonnes"], mass, 1e-10, f"{domain}: supported tonnes")
            for key, scale in (("tonnes", factor), ("known_density_tonnes", factor),
                               ("mass_weighted_grade", 1), ("contained_metal_tonnes", factor)):
                if base[key] is None:
                    _require(changed[key] is None, f"{domain}: {key} lost its null")
                else:
                    _require(changed[key] is not None, f"{domain}: {key} became null")
                    _close(changed[key], base[key]*scale, 1e-10*scale, f"{domain}: {key}")
    return before, after


def _interior_frame(block):
    if block["ore_fraction"] != 1 or block["grade"] is None:
        raise ValueError("Inheritance requires a fully interior block with estimated grade")
    center = np.array(vector(block["center"], "block center"))
    size = np.array(vector(block["size_m"], "block size", check=positive))
    axes = np.array([vector(axis, "block axis") for axis in block["axes"]])
    if (axes.shape != (3, 3) or not np.allclose(axes @ axes.T, np.eye(3), rtol=0, atol=1e-10)
        or not isclose(float(np.linalg.det(axes)), 1, rel_tol=0, abs_tol=1e-10)):
        raise ValueError("Block axes must form a right-handed orthonormal frame")
    return center, size, axes, finite(block["grade"], "block grade")


def check_inherited_refinement(parent, children, *, length_atol_m=1e-9, volume_atol_m3=1e-8, grade_atol=1e-10):
    """MR-6a. Check all eight inherited children in the parent local frame."""
    center, size, axes, grade = _interior_frame(parent)
    length_atol_m = positive(length_atol_m, "length tolerance")
    if np.min(size) <= 8*length_atol_m:
        raise ValueError("The numeric tolerance must resolve all eight octants")
    _require(len(children) == 8, "Exactly eight interior children are required")
    octants, volumes = set(), []
    for child in children:
        xyz, dimensions, local_axes, value = _interior_frame(child)
        offset = axes @ (xyz - center)
        _require(np.allclose(local_axes, axes, rtol=0, atol=1e-10), "Child block frame changed")
        _require(np.allclose(dimensions, size/2, rtol=0, atol=length_atol_m), "Child dimensions changed")
        _require(np.allclose(np.abs(offset), size/4, rtol=0, atol=length_atol_m), "Child is outside its octant")
        octants.add(tuple(offset > 0))
        _close(value, grade, positive(grade_atol, "grade tolerance"), "inherited grade", rtol=0)
        volumes.append(prod(dimensions))
    _require(octants == set(product((False, True), repeat=3)), "Duplicate or missing child octant")
    _close(fsum(volumes), prod(size), positive(volume_atol_m3, "volume tolerance"), "inherited volume")
    return fsum(volumes)


def check_reestimated_support(parent_variance, child_covariance, child_estimates, *, variance_atol=1e-10):
    """MR-6b. Compare the support variance of an equal-volume eight-block average.

    Covariances must refer to the same stationary grade model and to the same
    discretization as the parent average. Child estimates are allowed to vary.
    """
    tolerance = positive(variance_atol, "variance tolerance")
    parent_variance = finite(parent_variance, "modelled parent support variance", minimum=0)
    matrix = np.array(child_covariance, dtype=float)
    estimates = np.array(vector(child_estimates, "reestimated grades", size=8))
    if (matrix.shape != (8, 8) or not np.isfinite(matrix).all()
        or not np.allclose(matrix, matrix.T, rtol=0, atol=tolerance)
        or np.min(np.linalg.eigvalsh(matrix)) < -tolerance):
        raise ValueError("Child support covariance must be finite, symmetric and positive semidefinite")
    average_variance = float(np.trace(matrix)/8)
    _close(float(matrix.mean()), parent_variance, tolerance, "volume-support variance")
    _require(average_variance + tolerance >= parent_variance, "Larger support increased modelled dispersion")
    return dict(parent_variance=parent_variance, average_child_variance=average_variance,
                variance_reduction=average_variance-parent_variance, empirical_child_variance=float(estimates.var()))
