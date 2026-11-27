"""Offline geostatistical calculations on explicit supports and source rows."""

from collections import Counter, defaultdict
from itertools import product
from math import floor, fsum, prod

import numpy as np

from .geostat import rotation_matrix_zxy
from .phase3_inputs import finite, identifier, index_rows, integer, positive, provenance, vector
from .resource_audit import build_resource_audit_bundle, compute_block_nsr
from .gslib_contracts import (
    build_gslib_cokb3d_spec,
    build_gslib_ik3d_spec,
    build_gslib_nscore_spec,
    build_gslib_sgsim_spec,
    normal_score_transform_verify,
    summarize_conditional_simulations,
    verify_indicator_order_relations,
    verify_lmc_positive_definite,
)

__all__ = [
    "cell_declustering", "compute_qkna", "estimate_multi_domain", "swath_validation_4curve",
    "build_gslib_nscore_spec", "normal_score_transform_verify", "build_gslib_ik3d_spec",
    "verify_indicator_order_relations", "build_gslib_cokb3d_spec", "verify_lmc_positive_definite",
    "build_gslib_sgsim_spec", "summarize_conditional_simulations", "compute_block_nsr",
    "build_resource_audit_bundle",
]


def cell_declustering(samples, cell_sizes, *, offsets=None, origin=None, selection="minimum"):
    """Give equal mass to occupied cells and average the resulting sample weights."""
    rows = index_rows(samples, "sample_id")
    if not rows or not cell_sizes or selection not in {"minimum", "maximum"}:
        raise ValueError("Provide samples, a cell-size scan and a minimum or maximum selection rule")
    xyz = [vector(row["xyz"], "xyz") for row in samples]
    grades = [finite(row["grade"], "grade") for row in samples]
    origin = tuple(map(min, zip(*xyz))) if origin is None else vector(origin, "origin")
    offsets = list(product((0.0, 0.5), repeat=3)) if offsets is None else [
        vector(row, "offset", check=lambda value, label: finite(value, label, minimum=0)) for row in offsets
    ]
    if not offsets or any(v >= 1 for row in offsets for v in row) or len(set(offsets)) != len(offsets):
        raise ValueError("Provide unique fractional offsets in [0, 1)")
    scan = []
    for raw_size in cell_sizes:
        size = vector(raw_size, "cell size", check=positive) if isinstance(raw_size, (list, tuple)) else (
            positive(raw_size, "cell size"),
        ) * 3
        weights = [0.0] * len(xyz)
        occupancy = []
        scaled = [tuple((p - base) / d for p, base, d in zip(point, origin, size)) for point in xyz]
        for offset in offsets:
            cells = [tuple(floor(p - shift) for p, shift in zip(point, offset)) for point in scaled]
            counts = Counter(cells)
            occupancy.append(len(counts))
            for i, cell in enumerate(cells):
                weights[i] += 1.0 / (len(counts) * counts[cell])
        total = fsum(weights)
        weights = [weight / total for weight in weights]
        # There is no zero-weight sample. Close the normalization in input order.
        weights[-1] = 1.0 - sum(weights[:-1])
        mean = fsum(grade * weight for grade, weight in zip(grades, weights))
        scan.append((size, mean, occupancy, weights))
    sense = 1 if selection == "minimum" else -1
    best = min(range(len(scan)), key=lambda i: (sense * scan[i][1], prod(scan[i][0]), scan[i][0]))
    size, mean, _, weights = scan[best]
    naive_mean = fsum(grades) / len(grades)
    return dict(scan=[dict(cell_size_m=list(dimensions), mean=value, occupied_cells=counts)
                      for dimensions, value, counts, _ in scan],
                optimal_cell_size_m=list(size), optimal_scan_index=best, naive_mean=naive_mean,
                declustered_mean=mean, grade_difference=mean-naive_mean,
                weights=dict(zip(rows, weights)), weight_sum=sum(weights), sample_count=len(rows),
                origin_m=list(origin), offset_fractions=[list(row) for row in offsets], selection=selection,
                provenance=provenance("occupied-cell mean across shifted 3D grids",
                                      samples=samples, cell_sizes=cell_sizes, origin=origin,
                                      offsets=offsets, selection=selection))


def _axes(ranges, rotation):
    major, semi, minor = vector(ranges, "ranges_m", check=positive)
    if not major >= semi >= minor:
        raise ValueError("Ranges must be ordered major, semi-major, minor")
    # Surpac body axes are semi-major X, major Y, minor Z.
    return rotation_matrix_zxy(vector(rotation, "rotation_deg")) / np.array([semi, major, minor])


class _Covariance:
    def __init__(self, model):
        family = model["model"]
        self.nugget = finite(model["nugget"], "nugget", minimum=0)
        structures = model["structures"] if family == "nested_spherical" else [model]
        if family == "nested_spherical" and len(structures) < 2:
            raise ValueError("Nested spherical requires at least two structures")
        self.terms = []
        for item in structures:
            kernel = "spherical" if family == "nested_spherical" else family
            if kernel not in {"spherical", "exponential", "gaussian"}:
                raise ValueError("Unsupported covariance model")
            self.terms.append((kernel, positive(item["partial_sill"], "partial_sill"),
                               _axes(item["ranges_m"], item.get("rotation_deg", (0, 0, 0)))))
        self.point_variance = self.nugget + fsum(term[1] for term in self.terms)

    def __call__(self, offsets):
        covariance = self.nugget * np.all(offsets == 0.0, axis=-1)
        for kernel, sill, metric in self.terms:
            h = np.linalg.norm(offsets @ metric, axis=-1)
            if kernel == "spherical":
                h = np.minimum(h, 1.0)
                contribution = (1.0 - h) ** 2 * (1.0 + h / 2.0)
            elif kernel == "exponential":
                contribution = np.exp(-3.0 * h)
            else:
                contribution = np.exp(-3.0 * h ** 2)
            covariance += sill * contribution
        return covariance

    def average(self, left, right):
        chunk_rows = max(1, 262_144//len(right))
        sums = (float(self(left[i:i+chunk_rows, None, :] - right[None, :, :]).sum())
                for i in range(0, len(left), chunk_rows))
        return fsum(sums)/(len(left)*len(right))


def _block_grid(block, covariance):
    size = np.array(vector(block["size_m"], "size_m", check=positive))
    counts = vector(block["discretization"], "discretization",
                    check=lambda v, k: integer(v, k, minimum=1))
    if prod(counts) > 100_000:
        raise ValueError("Block discretization exceeds 100,000 points")
    steps = size / counts
    grid = np.array(list(product(*(np.arange(n) - (n-1)/2 for n in counts)))) * steps
    # Each lag occurs (nx-|ix|)(ny-|iy|)(nz-|iz|) times in the full pair sum.
    lags = np.array(list(product(*(range(1-n, n) for n in counts))))
    multiplicity = np.prod(counts - np.abs(lags), axis=1)
    variance = float(np.dot(covariance(lags * steps), multiplicity) / prod(counts) ** 2)
    return grid, variance


def _supports(samples, center):
    positions = np.array([vector(row["xyz"], "xyz") for row in samples], dtype=float).reshape(-1, 3) - center
    supports = []
    for row, position in zip(samples, positions):
        support = row.get("support")
        if support is None:
            supports.append(position[None, :])
            continue
        direction = np.array(vector(support["vector_m"], "support vector"))
        count = integer(support["points"], "support points", minimum=2, maximum=128)
        if not np.any(direction):
            raise ValueError("A composite support vector must have nonzero length")
        fraction = (np.arange(count) + 0.5) / count - 0.5
        supports.append(position + fraction[:, None] * direction)
    return positions, supports


def _neighborhood(samples, positions, config):
    radius = config["radius"]
    metric = _axes(radius, config.get("rotation_deg", (0, 0, 0))) if isinstance(radius, (list, tuple)) else (
        np.eye(3) / positive(radius, "radius")
    )
    minimum = integer(config["min_samples"], "min_samples", minimum=1)
    maximum = integer(config["max_samples"], "max_samples", minimum=minimum)
    per_hole = integer(config["max_per_hole"], "max_per_hole", minimum=1)
    holes = [identifier(row["hole_id"], "hole_id") for row in samples]
    distances = np.linalg.norm(positions @ metric, axis=1)
    order = sorted(np.flatnonzero(distances <= 1.0),
                   key=lambda i: (distances[i], samples[i]["sample_id"]))
    counts = Counter()
    selected = []
    for index in order:
        hole = holes[index]
        if counts[hole] < per_hole:
            counts[hole] += 1
            selected.append(int(index))
            if len(selected) == maximum:
                break
    return selected, distances, minimum


def _solve_candidate(samples, supports, selected, grid, sigma_b2, covariance):
    selected_supports = [supports[i] for i in selected]
    count = len(selected)
    matrix = np.empty((count, count))
    for i, left in enumerate(selected_supports):
        for j in range(i+1):
            matrix[i, j] = matrix[j, i] = covariance.average(left, selected_supports[j])
    cross = np.array([covariance.average(points, grid) for points in selected_supports])
    # Vann et al. use Cw - mu*1 = c. Scale the covariance rows and solve for mu/sill.
    scale = covariance.point_variance
    system = np.full((count+1, count+1), -1.0)
    system[:count, :count] = matrix / scale
    system[-1, -1] = 0.0
    rhs = np.r_[cross / scale, -1.0]
    normalized = matrix / scale
    try:
        np.linalg.cholesky(normalized)
        solution = np.linalg.solve(system, rhs)
        sk_weights = np.linalg.solve(normalized, rhs[:-1])
    except np.linalg.LinAlgError:
        return dict(status="SINGULAR_COVARIANCE")
    if not np.allclose(system @ solution, rhs, rtol=1e-9, atol=1e-11):
        return dict(status="UNSTABLE_SYSTEM")
    weights = solution[:-1]
    mu = float(solution[-1] * scale)
    cov = float(weights @ cross)
    var = float(weights @ matrix @ weights)
    kv = sigma_b2 + var - 2.0 * cov
    if kv < -1e-10 * scale or var <= 0:
        return dict(status="INCONSISTENT_COVARIANCE")
    kv = max(0.0, kv)
    negative = weights[weights < 0]
    grades = [samples[i].get("grade") for i in selected]
    return dict(status="ESTIMATED", weights=weights.tolist(), mu=mu,
                sample_covariance=matrix.tolist(), sample_block_covariance=cross.tolist(),
                regression_slope=float(1.0-mu/var), regression_slope_cov_over_var=cov/var,
                cov_block_estimate=cov, var_estimate=var, mu_identity_error=var-mu-cov,
                sigma_ok2=kv, kriging_efficiency=(sigma_b2-kv)/sigma_b2,
                negative_weight_count=len(negative), negative_weight_sum=float(negative.sum()),
                mean_weight=float(1.0-sk_weights.sum()),
                estimate=None if any(grade is None for grade in grades)
                else float(weights @ [finite(grade, "grade") for grade in grades]))


def compute_qkna(samples, block, variogram, neighborhoods):
    """Compare ordinary-kriging searches against a supported block and composites."""
    index_rows(samples, "sample_id")
    index_rows(neighborhoods, "candidate_id")
    if not neighborhoods:
        raise ValueError("At least one search candidate is required")
    center = vector(block["center"], "block center")
    covariance = _Covariance(variogram)
    grid, sigma_b2 = _block_grid(block, covariance)
    positions, supports = _supports(samples, center)
    candidates = []
    for search in neighborhoods:
        selected, distances, minimum = _neighborhood(samples, positions, search)
        solved = _solve_candidate(samples, supports, selected, grid, sigma_b2, covariance) if len(selected) >= minimum else {
            "status": "INSUFFICIENT_SAMPLES"
        }
        candidates.append(dict(candidate_id=search["candidate_id"], sigma_b2=sigma_b2,
                               sample_ids=[samples[i]["sample_id"] for i in selected],
                               normalized_search_distances=distances[selected].tolist(), **solved))
    ranked = sorted((row for row in candidates if row["status"] == "ESTIMATED"), key=lambda row: (
        abs(row["regression_slope"]-1), abs(row["mean_weight"]), abs(row["negative_weight_sum"]),
        -row["kriging_efficiency"], row["candidate_id"],
    ))
    return dict(candidates=candidates, ranking=[row["candidate_id"] for row in ranked],
                ranking_order=["slope distance to 1", "absolute SK mean weight",
                               "absolute negative-weight sum", "descending KE", "candidate ID"],
                block_discretization_points=len(grid), sigma_b2=sigma_b2, point_variance=covariance.point_variance,
                covariance_convention="Cw - mu*1 = c; sum(w) = 1",
                range_convention="finite spherical; 95% practical exponential and Gaussian",
                provenance=provenance("Vann, Jackson & Bertoli (2003), appendix covariance system",
                                      samples=samples, block=block, variogram=variogram,
                                      neighborhoods=neighborhoods))


def estimate_multi_domain(samples, blocks, variogram, neighborhood, *, boundary_mode="hard",
                          soft_boundary_m=None, contacts=None, idw_power=2.0):
    """Estimate each block using a hard boundary or explicitly mapped 3D contacts."""
    from .solid_topology import point_triangle_distance

    sample_rows = index_rows(samples, "sample_id")
    index_rows(blocks, "block_id")
    power = positive(idw_power, "IDW power")
    if boundary_mode not in {"hard", "soft"}:
        raise ValueError("boundary_mode must be hard or soft")
    patches = defaultdict(list)
    if boundary_mode == "soft":
        distance = positive(soft_boundary_m, "soft boundary distance")
        if not contacts:
            raise ValueError("Soft boundaries require explicit shared contact triangles")
        for contact in contacts:
            domains = [identifier(domain, "contact domain") for domain in contact["domains"]]
            if len(domains) != 2 or domains[0] == domains[1] or not contact["triangles"]:
                raise ValueError("Each contact must join two distinct domains with mapped geometry")
            for tri in contact["triangles"]:
                tri = np.array([vector(point, "contact xyz") for point in tri])
                if tri.shape != (3, 3) or not np.linalg.norm(np.cross(tri[1]-tri[0], tri[2]-tri[0])):
                    raise ValueError("Contact triangles must be nondegenerate")
                patches[frozenset(domains)].append(tri)
    if boundary_mode == "hard" and (soft_boundary_m is not None or contacts is not None):
        raise ValueError("Soft contact geometry belongs to boundary_mode=soft")

    by_domain = defaultdict(list)
    near_contact = defaultdict(list)
    for sample in samples:
        domain = identifier(sample["domain"], "sample domain")
        by_domain[domain].append(sample)
        finite(sample["grade"], "grade")
        point = np.array(vector(sample["xyz"], "sample xyz"))
        for pair, tris in patches.items():
            if domain in pair and min(point_triangle_distance(point, tri) for tri in tris) <= distance:
                near_contact[(pair, domain)].append(sample)

    covariance = _Covariance(variogram)
    estimates = []
    block_supports = {}
    for block in blocks:
        center = np.array(vector(block["center"], "block center"))
        domain = identifier(block["domain"], "block domain")
        eligible = list(by_domain[domain])
        for pair, tris in patches.items():
            if domain in pair and min(point_triangle_distance(center, tri) for tri in tris) <= distance:
                other_domain = next(iter(pair - {domain}))
                eligible.extend(near_contact[(pair, other_domain)])
        positions, supports = _supports(eligible, center)
        selected, distances, minimum = _neighborhood(eligible, positions, neighborhood)
        block_shape = (tuple(block["size_m"]), tuple(block["discretization"]))
        if block_shape not in block_supports:
            block_supports[block_shape] = _block_grid(block, covariance)
        grid, sigma_b2 = block_supports[block_shape]
        solved = _solve_candidate(eligible, supports, selected, grid, sigma_b2, covariance) if len(selected) >= minimum else {
            "status": "INSUFFICIENT_SAMPLES"
        }
        ids = [eligible[i]["sample_id"] for i in selected]
        borrowed = [sample_id for sample_id in ids if sample_rows[sample_id]["domain"] != domain]
        idw = nn = None
        if len(selected) >= minimum:
            d = distances[selected]
            d0 = d[0]
            weights = (d == 0).astype(float) if d0 == 0 else (d0 / d)**power
            grades = [eligible[i]["grade"] for i in selected]
            idw = float(np.average(grades, weights=weights))
            nn = grades[0]
        estimates.append(dict(block_id=block["block_id"], xyz=center.tolist(), domain=domain,
                              volume_m3=prod(block["size_m"]), ok=solved.get("estimate"),
                              ok_status=solved["status"], idw=idw, nn=nn,
                              nn_sample_id=ids[0] if nn is not None else None, sample_ids=ids,
                              cross_boundary_sample_ids=borrowed, sample_count=len(ids),
                              cross_boundary_fraction=len(borrowed)/len(ids) if ids else None))
    return dict(boundary_mode=boundary_mode, soft_boundary_m=soft_boundary_m, blocks=estimates,
                provenance=provenance("domain search with distance to shared contact triangles",
                                      samples=samples, blocks=blocks, variogram=variogram,
                                      neighborhood=neighborhood, boundary_mode=boundary_mode,
                                      soft_boundary_m=soft_boundary_m, contacts=contacts, idw_power=power))


def swath_validation_4curve(blocks, composites, slice_size_m, *, origin=None, threshold_pct=5.0):
    """Compare volume-weighted block estimates and equal-support composite means."""
    index_rows(blocks, "block_id")
    index_rows(composites, "sample_id")
    size = vector(slice_size_m, "slice size", check=positive) if isinstance(slice_size_m, (list, tuple)) else (
        positive(slice_size_m, "slice size"),
    ) * 3
    threshold = finite(threshold_pct, "threshold_pct", minimum=0)
    locations = [vector(row["xyz"], "swath xyz") for row in [*blocks, *composites]]
    if not locations:
        raise ValueError("Swath analysis needs blocks or composites")
    origin = tuple(map(min, zip(*locations))) if origin is None else vector(origin, "slice origin")
    by_axis = {}
    for dimension, axis in enumerate("xyz"):
        bins = defaultdict(lambda: ([], []))
        for i, point in enumerate(locations):
            index = floor((point[dimension] - origin[dimension]) / size[dimension])
            if i < len(blocks):
                bins[index][0].append(blocks[i])
            else:
                bins[index][1].append(composites[i-len(blocks)])
        sections = []
        for index, (members, assays) in sorted(bins.items()):
            ref = fsum(finite(row["grade"], "composite grade") for row in assays) / len(assays) if assays else None
            curves = {"composites": ref}
            counts = {}
            measured_volumes = {}
            flagged = []
            differences = {}
            for method in ("ok", "idw", "nn"):
                values = [(finite(row[method], method), positive(row["volume_m3"], "block volume"))
                          for row in members if row[method] is not None]
                count = len(values)
                volume = fsum(weight for _, weight in values)
                mean = fsum(value * weight for value, weight in values) / volume if count else None
                curves[method] = mean
                counts[method] = count
                measured_volumes[method] = volume
                pct = None
                if ref is not None and mean is not None:
                    if ref == 0:
                        pct = 0.0 if mean == 0 else None
                    else:
                        pct = 100*(mean-ref)/abs(ref)
                    if pct is None or abs(pct) > threshold:
                        flagged.append(method)
                differences[method] = pct
            sections.append(dict(slice_index=index, from_m=origin[dimension]+index*size[dimension],
                                 to_m=origin[dimension]+(index+1)*size[dimension], curves=curves,
                                 composite_count=len(assays), block_count=len(members),
                                 estimated_block_counts=counts, estimated_volumes_m3=measured_volumes,
                                 difference_from_composites_pct=differences, flagged_methods=flagged))
        by_axis[axis] = sections
    return dict(axes=by_axis, threshold_pct=threshold, origin_m=list(origin), slice_size_m=list(size),
                nn_weight_basis="source nearest-neighbour assignment weighted by represented block volume",
                provenance=provenance("centroid swaths with separate curve denominators", blocks=blocks,
                                      composites=composites, slice_size_m=size, origin=origin, threshold_pct=threshold))
