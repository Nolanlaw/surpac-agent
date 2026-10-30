"""Explicit small-neighbour geostatistics for conditional course experiments.

NumPy/SciPy are optional research dependencies, separate from the bridge runtime.
Spherical ranges are finite; the research exponential uses the practical (95%)
range and is not a verified Surpac exponential convention. Search and covariance
share the same anisotropic metric.

Rotation Convention:
    Native angles: rotation = [bearing, plunge, dip] in signed degrees.
    Sequence: Z-X-Y left-right-left (L-R-L).
    Axes: major = Y, semi-major = X, minor = Z.
    Signed machine rotations:
        Rz(-bearing) @ Rx(plunge) @ Ry(-dip)
        - 1st rotation around Z by -bearing (Left rotation = negative right)
        - 2nd rotation around X by +plunge (Right rotation)
        - 3rd rotation around Y by -dip (Left rotation = negative right)
    Metric transform:
        worldXYZ @ body_to_world * [semi_ratio, 1.0, minor_ratio]
    The signed convention matches the installed ellipsoid audit example and the
    saved/reopened synthetic native rotated, nested-spherical model.
"""
import math
from collections import Counter, deque

import numpy as np
from scipy.linalg import solve


def _validate_scalar(val, name):
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"{name} must be a real number, got {type(val).__name__}")
    val_float = float(val)
    if not math.isfinite(val_float):
        raise ValueError(f"{name} must be finite")
    return val_float


def rotation_matrix_zxy(rotation):
    """Compute 3D body-to-world rotation matrix from native Z-X-Y angles.

    Convention:
        rotation = [bearing, plunge, dip] in signed degrees.
        Sequence: Z-X-Y left-right-left (L-R-L).
        Machine rotations:
            Rz(-bearing)  # 1st rotation around Z (Left = negative right)
            Rx(plunge)    # 2nd rotation around X (Right = positive)
            Ry(-dip)      # 3rd rotation around Y (Left = negative right)
        body_to_world = Rz(-bearing) @ Rx(plunge) @ Ry(-dip)
        Major native axis: Y, semi-major: X, minor: Z.

    Checked against the installed ellipsoid audit's printed coordinates.
    """
    first, second, third = rotation
    a = math.radians(-first)
    b = math.radians(second)
    c = math.radians(-third)

    ca, sa = math.cos(a), math.sin(a)
    cb, sb = math.cos(b), math.sin(b)
    cc, sc = math.cos(c), math.sin(c)

    Rz = np.array([
        [ca, -sa, 0.0],
        [sa,  ca, 0.0],
        [0.0, 0.0, 1.0],
    ])
    Rx = np.array([
        [1.0, 0.0, 0.0],
        [0.0, cb, -sb],
        [0.0, sb,  cb],
    ])
    Ry = np.array([
        [ cc, 0.0, sc],
        [0.0, 1.0, 0.0],
        [-sc, 0.0, cc],
    ])
    return Rz @ Rx @ Ry


def transform(xyz, axis="iso", ratio=2.0, *, rotation=None, semi_ratio=None, minor_ratio=None):
    xyz = np.asarray(xyz, dtype=float)
    if not np.all(np.isfinite(xyz)):
        raise ValueError("Finite coordinates and anisotropy ratio >=1 required")
    if (xyz.ndim == 1 and xyz.shape[0] != 3) or (xyz.ndim == 2 and xyz.shape[1] != 3) or (xyz.ndim not in (1, 2)):
        raise ValueError("xyz must have shape (3,) or (N, 3)")

    if rotation is not None:
        if axis != "iso":
            raise ValueError(f"Cannot specify legacy axis={axis!r} when rotation is specified")
        if ratio != 2.0:
            raise ValueError(f"Cannot specify legacy ratio={ratio!r} when rotation is specified")
        if isinstance(rotation, (str, bytes)) or not hasattr(rotation, "__iter__"):
            raise ValueError("rotation must be an iterable of 3 angles")
        rot_list = list(rotation)
        if len(rot_list) != 3:
            raise ValueError("rotation must contain exactly 3 angles")
        angles = [_validate_scalar(a, "rotation angle") for a in rot_list]
        if semi_ratio is None or minor_ratio is None:
            raise ValueError("Both semi_ratio and minor_ratio are required when rotation is specified")
        sr = _validate_scalar(semi_ratio, "semi_ratio")
        mr = _validate_scalar(minor_ratio, "minor_ratio")
        if sr < 1.0:
            raise ValueError(f"semi_ratio must be >= 1.0, got {sr}")
        if mr < sr:
            raise ValueError(f"minor_ratio must be >= semi_ratio ({sr}), got {mr}")

        body_to_world = rotation_matrix_zxy(angles)
        scales = np.array([sr, 1.0, mr], dtype=float)
        return (xyz @ body_to_world) * scales

    if semi_ratio is not None or minor_ratio is not None:
        raise ValueError("semi_ratio and minor_ratio require rotation to be specified")

    if isinstance(ratio, bool) or not math.isfinite(ratio) or ratio < 1:
        raise ValueError("Finite coordinates and anisotropy ratio >=1 required")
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


def model_correlation(distance, config):
    structures = config.get("structures")
    if not structures:
        return correlation(distance, config["model"], config["range_m"])
    if config["model"] != "nested_spherical" or not 2 <= len(structures) <= 5:
        raise ValueError("Explicit nested spherical needs2..5 structures")
    result = np.zeros_like(np.asarray(distance, dtype=float))
    fraction = 0.
    for structure in structures:
        weight = float(structure["partial_sill_fraction"])
        if not math.isfinite(weight) or weight <= 0 or not math.isfinite(structure["range_m"]) or structure["range_m"] <= 0:
            raise ValueError("Positive finite spherical structure range and sill share required")
        fraction += weight
        result += weight * correlation(distance, "spherical", structure["range_m"])
    if abs(fraction - 1) > 1e-9:
        raise ValueError("Non-nugget structure sill shares must sum to1")
    return result


def neighbours(point, samples, config):
    if "rotation" in config or "semi_ratio" in config or "minor_ratio" in config:
        kwargs = {
            "rotation": config.get("rotation"),
            "semi_ratio": config.get("semi_ratio"),
            "minor_ratio": config.get("minor_ratio"),
        }
        if "axis" in config:
            kwargs["axis"] = config["axis"]
        if "ratio" in config:
            kwargs["ratio"] = config["ratio"]
        sample_coords = [s["xyz"] for s in samples] if samples else np.empty((0, 3), dtype=float)
        transformed = transform(sample_coords, **kwargs)
        target = transform(point, **kwargs)
    else:
        sample_coords = [s["xyz"] for s in samples] if samples else np.empty((0, 3), dtype=float)
        transformed = transform(sample_coords, config.get("axis", "iso"), config.get("ratio", 2.0))
        target = transform(point, config.get("axis", "iso"), config.get("ratio", 2.0))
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


def _valid_neighbour_choice(indices, distances, samples, config, tolerance):
    """Nearest-first selection with per-hole caps, leaving equal distances unordered."""
    if (len(indices) != len(set(indices)) or len(indices) > config["maximum"]
            or any(type(i) is not int or not 0 <= i < len(samples) for i in indices)):
        return False
    selected = set(indices)
    counts = Counter(samples[i]["hole_id"] for i in selected)
    if any(n > config["per_hole"] for n in counts.values()):
        return False
    if any(distances[i] > config["radius_m"] + tolerance for i in selected):
        return False
    furthest = max((distances[i] for i in selected), default=-1.)
    hole_furthest = {hole:max(distances[i] for i in selected if samples[i]["hole_id"] == hole) for hole in counts}
    for i, distance in enumerate(distances):
        if i in selected or distance > config["radius_m"] + tolerance:
            continue
        hole = samples[i]["hole_id"]
        if counts[hole] and distance < hole_furthest[hole] - tolerance:
            return False
        if counts[hole] < config["per_hole"] and (len(selected) < config["maximum"] or distance < furthest - tolerance):
            return False
    return True


def equidistant_neighbourhoods(point, samples, config, *, max_candidates=4096, stats=None):
    """Enumerate only nearest-first alternatives caused by numerical distance ties.

    This does not fit a model or change search parameters. The ordinary predictor
    keeps its deterministic stable ordering. A verifier may compare all native
    metrics against a permitted tied choice; that is not proof of actual informing
    sample IDs. The shared stats explicitly distinguish exhausted and capped work.
    """
    if type(max_candidates) is not int or max_candidates < 1:
        raise ValueError("Use a positive finite candidate budget")
    selected, distances, _, _ = neighbours(point, samples, config)
    tolerance = max(1e-10, config["radius_m"] * 1e-12)
    stats = stats if stats is not None else {}
    stats.update(candidates_yielded=0, enumeration_complete=False, truncated=False,
                 distance_tie_tolerance_m=tolerance)
    initial = tuple(sorted(selected))
    queue, seen, adjacency = deque([initial]), {initial}, {}
    while queue:
        current = queue.popleft()
        stats["candidates_yielded"] += 1
        yield list(current)
        current_set = set(current)
        for i in current:
            if i not in adjacency:
                adjacency[i] = np.flatnonzero(np.abs(distances - distances[i]) <= tolerance).tolist()
            for j in adjacency[i]:
                if j in current_set:
                    continue
                alternative = tuple(sorted(current_set - {i} | {j}))
                if alternative in seen or not _valid_neighbour_choice(alternative, distances, samples, config, tolerance):
                    continue
                if len(seen) >= max_candidates:
                    stats["truncated"] = True
                    return
                seen.add(alternative)
                queue.append(alternative)
    stats["enumeration_complete"] = True


def predict(point, samples, config, *, indices=None):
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
    if indices is not None:
        tolerance = max(1e-10, config["radius_m"] * 1e-12)
        if len(indices) != len(selected) or not _valid_neighbour_choice(indices, distances, samples, config, tolerance):
            raise ValueError("Requested neighbourhood is not an admissible nearest-first choice")
        selected = sorted(indices, key=lambda i:(distances[i],i))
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
            covariance = partial_sill*model_correlation(pair_d, config)
            covariance[np.diag_indices_from(covariance)] += nugget
            vector = partial_sill*model_correlation(d, config)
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
            "average_distance_m": float(d.mean()),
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
