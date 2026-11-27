"""GSLIB 2nd-edition parameter contracts and independent numerical checks."""

from itertools import combinations_with_replacement
from math import fsum
import re
from statistics import NormalDist

import numpy as np

from .phase3_inputs import finite, integer, positive, provenance, vector
from .spatial_contracts import content_fingerprint


_MANUAL = "https://claytonvdeutsch.com/wp-content/uploads/2019/03/GSLIB-Book-Second-Edition.pdf"
_KERNELS = {"spherical": 1, "exponential": 2, "gaussian": 3}


def _file(value):
    # Fortran consumes one literal file path per record. A portable scratch
    # workspace binds these relative, distinct names before native execution.
    if not isinstance(value, str) or re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}", value) is None:
        raise ValueError("Use plain portable filenames in the native workspace")
    return value


def _columns(values, size, *, allowed_zero=()):
    def column(value, i):
        return integer(value, "column number", minimum=0 if i in allowed_zero else 1)

    if len(values) != size:
        raise ValueError(f"Expected {size} GSLIB columns")
    return tuple(column(value, i) for i, value in enumerate(values))


def _limits(values):
    low, high = vector(values, "limits", size=2)
    if low >= high:
        raise ValueError("Lower limit must be below upper limit")
    return low, high


def _grid(grid):
    counts = vector(grid["counts"], "grid counts", check=lambda v, k: integer(v, k, minimum=1))
    origins = vector(grid["first_center"], "grid first cell center")
    sizes = vector(grid["cell_size_m"], "grid cell size", check=positive)
    return list(zip(counts, origins, sizes))


def _radii(values):
    radii = vector(values, "ranges", check=positive)
    if not radii[0] >= radii[1] >= radii[2]:
        raise ValueError("Use major, semi-major, minor order for radii")
    return radii


def _search(search, *, minimum=1):
    nmin = integer(search["min_samples"], "min_samples", minimum=minimum)
    nmax = integer(search["max_samples"], "max_samples", minimum=max(1, nmin))
    return (nmin, nmax), _radii(search["radii_m"]), vector(search["angles_deg"], "search angles")


def _structure(structure, sill):
    model = structure["model"]
    if model not in _KERNELS:
        raise ValueError("Use a spherical, exponential or Gaussian structure")
    return [(_KERNELS[model], sill, *vector(structure["angles_deg"], "GSLIB model angles")),
            _radii(structure["ranges_m"])]


def _variogram(model):
    structures = model["structures"]
    nugget = finite(model["nugget"], "nugget", minimum=0)
    if not structures:
        raise ValueError("Provide at least one structured covariance term")
    records = [(len(structures), nugget)]
    for item in structures:
        records.extend(_structure(item, positive(item["partial_sill"], "partial sill")))
    return records


def _spec(program, figure, records, *, inputs, outputs, must_be_absent=(), **attributes):
    names = [*inputs, *outputs, *must_be_absent]
    if len({name.casefold() for name in names}) != len(names):
        raise ValueError("GSLIB input, output and unused file names must be distinct")
    lines = [f"Parameters for {program}", "", "START OF PARAMETERS:"]
    lines.extend(" ".join(str(field) for field in value) if isinstance(value, (tuple, list)) else str(value)
                 for value in records)
    parameter_text = "\n".join(lines) + "\n"
    from hashlib import sha256

    return dict(schema="surpac-gslib-parameters/v1", program=program, target="Surpac 2020 GSLIB interface",
                dialect="Deutsch and Journel, GSLIB second edition", figure=figure, reference=_MANUAL,
                parameter_text=parameter_text, parameter_sha256=sha256(parameter_text.encode("ascii")).hexdigest(),
                input_files=list(inputs), output_files=list(outputs), must_be_absent=list(must_be_absent),
                native_execution_status="PLANNED", **attributes)


def build_gslib_nscore_spec(data_file, output_file, transform_file, *, value_column, weight_column, trim,
                           reference_distribution=None):
    data, output, transform = map(_file, (data_file, output_file, transform_file))
    columns = _columns((value_column, weight_column), 2, allowed_zero=(1,))
    if reference_distribution is None:
        ref_file = "_unused_nscore_reference.dat"
        reference_columns = (1, 0)
        inputs, absent = (data,), (ref_file,)
    else:
        ref_file = _file(reference_distribution["file"])
        reference_columns = _columns(reference_distribution["columns"], 2, allowed_zero=(1,))
        inputs, absent = (data, ref_file), ()
    return _spec("NSCORE", "VI.16", [data, columns, _limits(trim), int(reference_distribution is not None),
                                    ref_file, reference_columns, output, transform],
                 inputs=inputs, outputs=(output, transform), must_be_absent=absent)


def _indicator(thresholds, global_cdf, variograms):
    cuts = [finite(value, "threshold") for value in thresholds]
    cdf = [finite(value, "CDF", minimum=0, maximum=1) for value in global_cdf]
    if not cuts or not len(cuts) == len(cdf) == len(variograms) or any(a >= b for a, b in zip(cuts, cuts[1:])):
        raise ValueError("Provide strictly ascending thresholds with matching CDF and variograms")
    if any(a > b for a, b in zip(cdf, cdf[1:])):
        raise ValueError("The global CDF must be nondecreasing")
    return [len(cuts), cuts, cdf], [record for model in variograms for record in _variogram(model)]


def _soft_indicator(soft_data, count):
    if soft_data is None:
        return "_unused_soft_indicator.dat", (1, 2, 3, *range(4, 4+count))
    return _file(soft_data["file"]), _columns(soft_data["columns"], 3+count, allowed_zero=(0, 1, 2))


def build_gslib_ik3d_spec(data_file, output_file, debug_file, *, columns, trim, thresholds, global_cdf,
                          variograms, grid, search, soft_data=None, ordinary=True):
    data, output, debug = map(_file, (data_file, output_file, debug_file))
    data_columns = _columns(columns, 4, allowed_zero=(0, 1, 2))
    indicators, models = _indicator(thresholds, global_cdf, variograms)
    soft_file, soft_columns = _soft_indicator(soft_data, indicators[0])
    jack = "_unused_ik_jackknife.dat"
    selection, radii, angles = _search(search)
    inputs = (data, soft_file) if soft_data else (data,)
    absent = (jack,) if soft_data else (jack, soft_file)
    records = [1, 0, jack, data_columns, *indicators, data, data_columns, soft_file, soft_columns,
               _limits(trim), 0, debug, output, *_grid(grid), selection, radii, angles, 0,
               (0, indicators[1][0]), int(ordinary), *models]
    return _spec("IK3D", "IV.8", records, inputs=inputs, outputs=(debug, output),
                 must_be_absent=absent, thresholds=indicators[1], indicator_convention="P(Z <= threshold)")


def verify_lmc_positive_definite(matrices, *, tolerance=1e-10):
    """Check symmetry and PSD for every nugget or structured coregionalization matrix."""
    tolerance = positive(tolerance, "relative eigenvalue tolerance")
    if not len(matrices):
        raise ValueError("Provide at least one LMC matrix")
    result = []
    shape = None
    for index, matrix in enumerate(matrices):
        values = np.array([[finite(v, "LMC entry") for v in row] for row in matrix], dtype=float)
        if values.ndim != 2 or values.shape[0] < 2 or values.shape[0] != values.shape[1]:
            raise ValueError("LMC matrices must be square, with at least two variables")
        if shape is not None and shape != values.shape:
            raise ValueError("All LMC matrices must have the same dimensions")
        shape = values.shape
        scale = float(np.max(np.abs(values)))
        symmetry_error = float(np.max(np.abs(values-values.T)))
        symmetry = symmetry_error <= scale * tolerance
        eigenvalues = np.linalg.eigvalsh((values+values.T)*0.5) if symmetry else None
        eigen_tolerance = tolerance * float(np.max(np.abs(eigenvalues))) if symmetry else None
        result.append(dict(index=index, eigenvalues=eigenvalues.tolist() if symmetry else None,
                           symmetric=symmetry, max_asymmetry=symmetry_error,
                           eigenvalue_tolerance=eigen_tolerance,
                           positive_semidefinite=bool(symmetry and eigenvalues[0] >= -eigen_tolerance),
                           positive_definite=bool(symmetry and eigenvalues[0] > eigen_tolerance)))
    return dict(valid=all(row["positive_semidefinite"] for row in result), matrices=result,
                tolerance=tolerance, provenance=provenance("structure-wise symmetric eigenvalue test",
                                                           matrices=matrices, tolerance=tolerance))


def build_gslib_cokb3d_spec(data_file, output_file, debug_file, *, columns, trim, grid, discretization,
                            search, secondary_max_samples, secondary_radii_m, means, nugget_matrix,
                            structures, kriging_type=2):
    data, output, debug = map(_file, (data_file, output_file, debug_file))
    nvar = len(means)
    if nvar < 2 or not structures:
        raise ValueError("Cokriging needs at least two variables and structured covariance")
    columns = _columns(columns, nvar+3, allowed_zero=(0, 1, 2))
    matrices = [nugget_matrix, *(item["sill_matrix"] for item in structures)]
    lmc = verify_lmc_positive_definite(matrices)
    if not lmc["valid"] or len(nugget_matrix) != nvar:
        raise ValueError("Cokriging requires a positive-semidefinite LMC consistent with the data columns")
    selection, radii, angles = _search(search)
    discretization = vector(discretization, "block discretization", check=lambda v, k: integer(v, k, minimum=1))
    secondary_count = integer(secondary_max_samples, "maximum secondary data", minimum=1)
    absent = "_unused_cokb3d_covariate.dat"
    records = [data, nvar, columns, _limits(trim), 0, absent, 1, 0, debug, output, *_grid(grid),
               discretization, (*selection, secondary_count), radii, _radii(secondary_radii_m), angles,
               integer(kriging_type, "kriging type", maximum=2), vector(means, "means", size=nvar)]
    for i, j in combinations_with_replacement(range(nvar), 2):
        records.extend([(i+1, j+1), (len(structures), nugget_matrix[i][j])])
        for item in structures:
            records.extend(_structure(item, finite(item["sill_matrix"][i][j], "sill")))
    return _spec("COKB3D", "IV.7", records, inputs=(data,), outputs=(debug, output),
                 must_be_absent=(absent,), lmc=lmc)


def build_gslib_sgsim_spec(data_file, output_file, debug_file, *, program="SGSIM", columns, trim, grid, search,
                           seed, realizations, max_simulated_neighbors, value_limits, variogram=None,
                           transform_file=None, indicator=None, ordinary=True):
    """Plan conditional SGSIM or continuous SISIM with fixed, explicit seed."""
    data, output, debug = map(_file, (data_file, output_file, debug_file))
    seed = integer(seed, "seed", minimum=1, maximum=2_147_483_647)
    if seed % 2 != 1:
        raise ValueError("Use an odd GSLIB random seed")
    realizations = integer(realizations, "realizations", minimum=1)
    simulated = integer(max_simulated_neighbors, "maximum simulated nodes", minimum=1)
    low, high = _limits(value_limits)
    selection, radii, angles = _search(search, minimum=0)
    common = [0, debug, output, realizations, *_grid(grid), seed]
    if program == "SGSIM":
        if variogram is None or indicator is not None or transform_file is None:
            raise ValueError("SGSIM requires its variogram and transformation table output")
        transform = _file(transform_file)
        data_columns = (*_columns(columns, 5, allowed_zero=(0, 1, 2, 4)), 0)
        unused_ref, unused_secondary = "_unused_sgsim_reference.dat", "_unused_sgsim_secondary.dat"
        inputs, outputs = (data,), (debug, output, transform)
        absent = (unused_ref, unused_secondary)
        records = [
            data, data_columns, _limits(trim), 1, transform, 0, unused_ref, (1, 0), (low, high),
            (1, low), (1, high), *common, selection, simulated, 0, (0, 1), 0, radii, angles,
            (int(ordinary), 0.0, 1.0), unused_secondary, 1, *_variogram(variogram),
        ]
        figure = "V.14"
    elif program == "SISIM":
        if indicator is None or transform_file is not None or variogram is not None:
            raise ValueError("SISIM requires thresholds, global CDF and per-threshold variograms")
        if selection[0] != 0:
            raise ValueError("SISIM reads a maximum original data count and has no minimum count field")
        indicators, models = _indicator(indicator["thresholds"], indicator["global_cdf"], indicator["variograms"])
        if not low < indicators[1][0] <= indicators[1][-1] < high:
            raise ValueError("SISIM value limits must enclose its thresholds")
        soft = indicator.get("soft_data")
        soft_file, soft_cols = _soft_indicator(soft, indicators[0])
        tab = "_unused_sisim_tabulated.dat"
        inputs, outputs = (data, soft_file) if soft else (data,), (debug, output)
        absent = (tab,) if soft else (tab, soft_file)
        records = [1, *indicators, data, _columns(columns, 4, allowed_zero=(0, 1, 2)),
                   soft_file, soft_cols, 0, (0.0,)*indicators[0], _limits(trim), (low, high),
                   (1, low), (1, 1.0), (1, high), tab, (1, 0), *common, selection[1], simulated,
                   integer(soft["max_samples"], "maximum soft data", minimum=1) if soft else 0,
                   0, (0, 1), 0, radii, angles, (0, indicators[1][0]), int(ordinary), *models]
        figure = "V.16"
    else:
        raise ValueError("Simulation program must be SGSIM or SISIM")
    return _spec(program, figure, records, inputs=inputs, outputs=outputs, must_be_absent=absent,
                 seed=seed, realizations=realizations, grid_order="x fastest, then y, z, realization")


def normal_score_transform_verify(values, *, weights=None, native_scores=None, tolerance=1e-5):
    """Verify weighted mid-CDF quantiles and reverse interpolation on observed support."""
    grades = [finite(value, "grade") for value in values]
    masses = [1.0]*len(grades) if weights is None else [positive(w, "weight") for w in weights]
    if not grades or len(grades) != len(masses):
        raise ValueError("Supply a grade for each positive weight")
    tolerance = positive(tolerance, "normal score tolerance")
    normal = NormalDist()
    groups = {}
    total = fsum(masses)
    for grade, weight in sorted(zip(grades, masses)):
        groups.setdefault(grade, []).append(weight/total)
    cumulative = 0.0
    table = []
    for grade, mass in groups.items():
        width = fsum(mass)
        p = cumulative + width/2
        table.append(dict(value=grade, probability=p, normal_score=normal.inv_cdf(p),
                          cdf_interval=[cumulative, min(1.0, cumulative+width)]))
        cumulative += width
    by_grade = {row["value"]: row for row in table}
    scores = [by_grade[value]["normal_score"] for value in grades]
    knots = [row["normal_score"] for row in table]
    back = np.interp(scores, knots, list(groups))
    error = float(np.max(np.abs(back - grades)))
    quantile_error = max(abs(normal.cdf(row["normal_score"])-row["probability"]) for row in table)
    native = None
    if native_scores is not None:
        candidate = [finite(value, "native score") for value in native_scores]
        if len(candidate) != len(grades):
            raise ValueError("Supply one native normal score per source value")
        violations = []
        for index, (grade, score) in enumerate(zip(grades, candidate)):
            expected = by_grade[grade]
            low, high = expected["cdf_interval"]
            if len(groups[grade]) == 1:
                admitted = abs(score-expected["normal_score"]) <= tolerance
            else:
                # Classic NSCORE may break ties; any such score must stay in the tie's probability mass.
                admitted = low-tolerance <= normal.cdf(score) <= high+tolerance
            if not admitted:
                violations.append(index)
        ranges = {}
        for grade, score in zip(grades, candidate):
            ranges.setdefault(grade, []).append(score)
        order_violations = [i for i, (a, b) in enumerate(zip(groups, list(groups)[1:]))
                            if max(ranges[a]) > min(ranges[b]) + tolerance]
        native = dict(pass_check=not violations and not order_violations,
                      quantile_violation_indices=violations, order_violation_pairs=order_violations)
    return dict(scores=scores, inverse_values=back.tolist(), transform_table=table,
                monotonic=all(a < b for a, b in zip(knots, knots[1:])),
                max_inverse_error=error, max_quantile_error=quantile_error, native_check=native,
                tie_method="pooled equal values at weighted mid-CDF; native ties checked by probability interval",
                provenance=provenance("weighted empirical normal score", values=values, weights=weights,
                                      native_scores=native_scores, tolerance=tolerance))


def _bounded_pava(row):
    pools = []
    for value in row:
        pools.append((value, 1))
        while len(pools) >= 2:
            right, nright = pools[-1]
            left, nleft = pools[-2]
            if left/nleft <= right/nright:
                break
            pools[-2:] = [(left+right, nleft+nright)]
    return [min(1.0, max(0.0, total/count)) for total, count in pools for _ in range(count)]


def verify_indicator_order_relations(thresholds, probabilities):
    """Audit CDF order and compute its bounded least-squares isotonic correction."""
    cuts = [finite(threshold, "threshold") for threshold in thresholds]
    if not cuts or any(a >= b for a, b in zip(cuts, cuts[1:])):
        raise ValueError("Thresholds must be strictly ascending")
    result = []
    for index, values in enumerate(probabilities):
        row = vector(values, "indicator CDF probabilities", size=len(cuts))
        order = [i for i, (a, b) in enumerate(zip(row, row[1:])) if a > b]
        bounds = [i for i, value in enumerate(row) if not 0 <= value <= 1]
        corrected = _bounded_pava(row)
        result.append(dict(index=index, order_violation_pairs=order, out_of_bounds_indices=bounds,
                           corrected_cdf=corrected, max_abs_correction=max(abs(a-b) for a, b in zip(row, corrected))))
    return dict(rows=result, thresholds=cuts, rows_checked=len(result),
                rows_corrected=sum(bool(row["order_violation_pairs"] or row["out_of_bounds_indices"]) for row in result),
                order_violation_count=sum(len(row["order_violation_pairs"]) for row in result),
                bounds_violation_count=sum(len(row["out_of_bounds_indices"]) for row in result),
                provenance=provenance("bounded CDF isotonic least squares",
                                      thresholds=thresholds, probabilities=probabilities))


def summarize_conditional_simulations(realizations, *, seed, program, repeated_realizations=None):
    """Summarize replayed outputs with explicit per-cell realization coverage."""
    seed = integer(seed, "seed", minimum=1, maximum=2_147_483_647)
    if program not in {"SGSIM", "SISIM"} or seed % 2 != 1:
        raise ValueError("Use SGSIM/SISIM and an odd GSLIB seed")
    if not len(realizations) or not len(realizations[0]):
        raise ValueError("Provide realizations on a common nonempty cell grid")
    width = len(realizations[0])

    def validated(rows):
        if len(rows) != len(realizations) or any(len(row) != width for row in rows):
            raise ValueError("Realizations and replay must have the same shape")
        return [[None if value is None else finite(value, "simulated value") for value in row] for row in rows]

    values = validated(realizations)
    value_hash = content_fingerprint(values)
    replay_hash = None if repeated_realizations is None else content_fingerprint(validated(repeated_realizations))
    cells = []
    for i, column in enumerate(zip(*values)):
        observed = [value for value in column if value is not None]
        quantiles = np.quantile(observed, (0.1, 0.5, 0.9), method="linear").tolist() if observed else (None,)*3
        cells.append(dict(cell_index=i, realization_count=len(observed), realization_denominator=len(values),
                          e_type=fsum(observed)/len(observed) if observed else None,
                          p10=quantiles[0], p50=quantiles[1], p90=quantiles[2]))
    return dict(program=program, seed=seed, realization_count=len(values), cells=cells,
                value_sha256=value_hash, repeated_value_sha256=replay_hash,
                same_seed_replay_matches=None if replay_hash is None else value_hash == replay_hash,
                quantile_convention="sample non-exceedance quantiles, linear interpolation")
