"""Explicit small-neighbour geostatistics for conditional course experiments.

NumPy/SciPy are optional research dependencies, separate from the bridge runtime.
Spherical ranges are finite; exponential range is the practical (95%) range,
matching PyKrige. Search and covariance use the same axis-aligned metric.
"""
import math

import numpy as np
from scipy.linalg import solve


def transform(xyz, axis="iso", ratio=2.0):
    xyz = np.asarray(xyz, dtype=float)
    if not np.all(np.isfinite(xyz)) or not math.isfinite(ratio) or ratio<1:
        raise ValueError('Finite coordinates and anisotropy ratio >=1 required')
    scales = np.ones(3)
    if axis != "iso":
        if axis not in ("x", "y", "z") or ratio < 1:
            raise ValueError("Invalid anisotropy")
        scales[:] = ratio
        scales["xyz".index(axis)] = 1.0
    return xyz * scales


def correlation(distance, model, range_m):
    h = np.asarray(distance, dtype=float) / range_m
    if model == "spherical":
        return np.where(h < 1, 1 - 1.5*h + 0.5*h**3, 0.0)
    if model == "exponential":
        return np.exp(-3*h)
    raise ValueError("Unsupported variogram")


def neighbours(point, samples, config):
    transformed = transform([s["xyz"] for s in samples], config.get("axis", "iso"),config.get('ratio',2.0))
    target = transform(point, config.get("axis", "iso"),config.get('ratio',2.0))
    distances = np.linalg.norm(transformed-target, axis=1)
    counts, selected = {}, []
    for index in np.argsort(distances, kind="stable"):
        if distances[index] > config["radius_m"]:
            break
        hole = samples[index]["hole_id"]
        if counts.get(hole, 0) >= config["per_hole"]:
            continue
        selected.append(int(index))
        counts[hole] = counts.get(hole, 0)+1
        if len(selected) == config["maximum"]:
            break
    return selected, distances, transformed, target


def predict(point, samples, config):
    """Return unmodified estimate and diagnostics; missing remains explicit.

    No grade clipping or numerical-failure fallback is performed here. The caller
    may use its training-only mean for neighbourhood insufficiency and must count it.
    """
    values = np.array([s["grade"] for s in samples])
    lengths = np.array([s["length_m"] for s in samples])
    baseline = float(np.average(values, weights=lengths))
    if config["family"] == "mean":
        return {"grade": baseline, "samples": len(samples),
                "holes": len({s["hole_id"] for s in samples}), "fallback": False,
                "indices": [], "weights": [], "variance": None, "negative_weights": 0}
    selected, distances, xyz, target = neighbours(point, samples, config)
    if len(selected) < config["minimum"]:
        return {"grade": None, "samples": len(selected),
                "holes": len({samples[i]["hole_id"] for i in selected}),
                "fallback": True, "indices": selected, "weights": [],
                "variance": None, "negative_weights": 0}
    d = distances[selected]
    variance = None
    if config["family"].startswith("idw"):
        if np.any(d < 1e-10):
            weights = (d < 1e-10).astype(float)
        else:
            weights = d ** -config["power"]
        weights /= weights.sum()
    elif config["family"] == "ok":
        sill = float(config['total_sill']) if 'total_sill' in config else float(np.average((values-baseline)**2, weights=lengths))
        if not math.isfinite(sill) or sill<0:
            raise ValueError('Kriging total sill must be finite and nonnegative')
        if sill < 1e-14:
            weights = np.full(len(selected), 1/len(selected))
            variance = 0.0
        else:
            nugget = config["nugget_fraction"] * sill
            partial_sill = sill-nugget
            local = xyz[selected]
            pair_d = np.linalg.norm(local[:, None, :]-local[None, :, :], axis=2)
            covariance = partial_sill*correlation(pair_d, config["model"], config["range_m"])
            covariance[np.diag_indices_from(covariance)] += nugget
            vector = partial_sill*correlation(d, config["model"], config["range_m"])
            vector[d < 1e-10] += nugget  # exact sample prediction
            n = len(selected)
            matrix = np.ones((n+1, n+1))
            matrix[:n, :n] = covariance
            matrix[n, n] = 0
            solution = solve(matrix, np.r_[vector, 1.0], assume_a="sym", check_finite=False)
            weights = solution[:n]
            variance = float(sill-weights@vector-solution[n])
            if variance < -1e-7*max(sill, 1):
                raise ArithmeticError("Negative point kriging variance")
    else:
        raise ValueError("Unsupported family")
    if not np.all(np.isfinite(weights)) or abs(float(weights.sum())-1) > 1e-8:
        raise ArithmeticError("Invalid interpolation weights")
    return {"grade": float(weights@values[selected]), "samples": len(selected),
            "holes": len({samples[i]["hole_id"] for i in selected}), "fallback": False,
            "indices": selected, "weights": weights.tolist(), "variance": variance,
            "negative_weights": int(np.sum(weights < -1e-10)),
            "nearest_distance_m": float(d[0]),
            "effective_samples": float(1/(weights@weights))}


def candidates():
    """Finite predeclared grid. Order is the deterministic tie breaker."""
    result = [{"id": "mean", "family": "mean"}]
    common = {"minimum": 3, "maximum": 15, "per_hole": 3, "axis": "iso"}
    original = dict(common, id="original_idw", family="idw_iso", radius_m=100, power=2)
    result.append(original)
    for radius in (50, 100, 200):
        for power in (1, 2):
            for maximum, per_hole in ((15, 1), (15, 3), (30, 3)):
                config = dict(common, family="idw_iso", radius_m=radius,
                              power=power, maximum=maximum, per_hole=per_hole)
                if all(config[k] == original[k] for k in config):
                    continue
                config["id"] = f"idw_r{radius}_p{power}_n{maximum}_h{per_hole}"
                result.append(config)
    for axis in ("x", "y", "z"):
        for radius in (100, 200):
            for power in (1, 2):
                result.append(dict(common, family="idw_aniso", axis=axis, radius_m=radius,
                                   power=power, id=f"idw_{axis}2_r{radius}_p{power}"))
    for model in ("spherical", "exponential"):
        for range_m in (25, 75, 150):
            for nugget in (.25, .75, .95):
                for axis in ("iso", "y"):
                    result.append(dict(common, family="ok", axis=axis, radius_m=200,
                                       model=model, range_m=range_m, nugget_fraction=nugget,
                                       id=f"ok_{model}_{axis}_a{range_m}_n{nugget}"))
    return result
