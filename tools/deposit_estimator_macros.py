"""Estimator macros and settings normalization for Surpac deposit workflows.

Provides normalized estimator settings, geostat prediction configurations,
and native Surpac Tcl macro rendering for Inverse Distance Weighting (IDW)
and Ordinary Kriging (OK) deposit estimation scenarios.
"""
import math
import pathlib
import re
from typing import Any, Mapping


def _validate_finite_float(val: Any, name: str, *, positive: bool = True, ge_zero: bool = False, max_val: float | None = None) -> float:
    if val is None:
        raise ValueError(f"{name} cannot be None")
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"{name} must be numeric, got {type(val).__name__}")
    if not math.isfinite(val):
        raise ValueError(f"{name} must be finite, got {val}")
    val_f = float(val)
    if positive and val_f <= 0:
        raise ValueError(f"{name} must be positive (> 0), got {val_f}")
    if ge_zero and val_f < 0:
        raise ValueError(f"{name} must be non-negative (>= 0), got {val_f}")
    if max_val is not None and val_f > max_val:
        raise ValueError(f"{name} must be <= {max_val}, got {val_f}")
    return val_f


def _validate_count(val: Any, name: str, min_val: int = 1, max_val: int = 100) -> int:
    if val is None:
        raise ValueError(f"{name} cannot be None")
    if isinstance(val, bool):
        raise ValueError(f"{name} must be an integer, got bool")
    if isinstance(val, float):
        if not math.isfinite(val) or not val.is_integer():
            raise ValueError(f"{name} must be an integer, got {val}")
        val = int(val)
    elif not isinstance(val, int):
        raise ValueError(f"{name} must be an integer, got {type(val).__name__}")
    if not (min_val <= val <= max_val):
        raise ValueError(f"{name} must be between {min_val} and {max_val}, got {val}")
    return val


def estimator_settings(parameters: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and normalize estimation parameters.

    Returns a normalized settings dictionary with base grid/composite/search keys,
    method ('idw' | 'ordinary_kriging'), anisotropy ('axis', 'ratio'), and
    variogram configuration (None for IDW; explicit spherical scenario for OK).
    """
    if not isinstance(parameters, Mapping):
        raise ValueError("parameters must be a mapping/dict")

    # Base keys validation
    cell_size_m = _validate_finite_float(parameters.get("cell_size_m"), "cell_size_m", positive=True)
    # Rendering/search utilities do not perform compositing. A full deposit plan
    # requires these fields separately; preserve the older narrow macro API.
    composite_length_m = _validate_finite_float(parameters["composite_length_m"], "composite_length_m", positive=True) if 'composite_length_m' in parameters else None
    minimum_coverage_fraction = _validate_finite_float(
        parameters["minimum_coverage_fraction"], "minimum_coverage_fraction", positive=True, max_val=1.0
    ) if 'minimum_coverage_fraction' in parameters else None
    radius_m = _validate_finite_float(parameters.get("radius_m"), "radius_m", positive=True)
    power = _validate_finite_float(parameters.get("power"), "power", positive=True)

    minimum_samples = _validate_count(parameters.get("minimum_samples"), "minimum_samples", 1, 100)
    maximum_samples = _validate_count(parameters.get("maximum_samples"), "maximum_samples", 1, 100)
    per_hole = _validate_count(parameters.get("per_hole"), "per_hole", 1, 100)
    minimum_holes = _validate_count(parameters.get("minimum_holes"), "minimum_holes", 1, 100)

    if minimum_samples > maximum_samples:
        raise ValueError(f"minimum_samples ({minimum_samples}) cannot exceed maximum_samples ({maximum_samples})")
    if per_hole > maximum_samples:
        raise ValueError(f"per_hole ({per_hole}) cannot exceed maximum_samples ({maximum_samples})")
    if minimum_holes > maximum_samples:
        raise ValueError(f"minimum_holes ({minimum_holes}) cannot exceed maximum_samples ({maximum_samples})")

    cap_raw = parameters.get("cap")
    if cap_raw is not None:
        cap = _validate_finite_float(cap_raw, "cap", positive=True)
    else:
        cap = None

    # Method validation
    method = parameters.get("method", "idw")
    if not isinstance(method, str) or method not in ("idw", "ordinary_kriging"):
        raise ValueError(f"Unsupported method: {method!r}. Allowed: 'idw', 'ordinary_kriging'")

    # Anisotropy validation. Rotations are signed native machine angles, not
    # automatically interpreted down-positive geological orientations.
    anisotropy_in = parameters.get("anisotropy")
    rotated = None
    if isinstance(anisotropy_in, Mapping) and anisotropy_in.get("rotation") is not None:
        if any(anisotropy_in.get(k) is not None for k in ("axis", "ratio")):
            raise ValueError("Choose rotated or legacy axis anisotropy, without conflicting fields")
        angles = anisotropy_in["rotation"]
        if not isinstance(angles, (list, tuple)) or len(angles) != 3:
            raise ValueError("Supply all3 signed Surpac ZXY LRL angles")
        angles = [_validate_finite_float(x, "rotation angle", positive=False) for x in angles]
        if not (0 <= angles[0] <= 360 and -90 <= angles[1] <= 90 and -90 <= angles[2] <= 90):
            raise ValueError("Native bearing must be0..360, plunge/dip -90..90 degrees")
        semi = _validate_finite_float(anisotropy_in.get("semi_ratio"), "semi_ratio", max_val=100)
        minor = _validate_finite_float(anisotropy_in.get("minor_ratio"), "minor_ratio", max_val=100)
        if not 1 <= semi <= minor:
            raise ValueError("Native ratios need1 <= semi_ratio <= minor_ratio")
        rotated = dict(rotation=angles, semi_ratio=semi, minor_ratio=minor)
        axis, ratio = "rotated", None
    if anisotropy_in is None:
        axis = "iso"
        ratio = 1.0
    elif rotated is None:
        if not isinstance(anisotropy_in, Mapping):
            raise ValueError("anisotropy must be a dictionary/mapping")
        axis_raw = anisotropy_in.get("axis")
        if not isinstance(axis_raw, str):
            raise ValueError(f"anisotropy axis must be a string, got {type(axis_raw).__name__}")
        axis = axis_raw.lower().strip()
        if axis not in ("iso", "x", "y", "z"):
            raise ValueError(f"Invalid anisotropy axis: {axis!r}. Allowed: 'iso', 'x', 'y', 'z'")

        ratio_raw = anisotropy_in.get("ratio")
        if axis == "iso":
            if ratio_raw is not None:
                ratio_val = _validate_finite_float(ratio_raw, "anisotropy ratio", positive=True)
                if abs(ratio_val - 1.0) > 1e-9:
                    raise ValueError(f"Isotropic anisotropy requires ratio == 1, got {ratio_val}")
                ratio = 1.0
            else:
                ratio = 1.0
        else:
            if ratio_raw is None:
                raise ValueError(f"Non-isotropic axis {axis!r} requires explicit ratio")
            ratio_val = _validate_finite_float(ratio_raw, "anisotropy ratio", positive=True)
            if not (1.0 <= ratio_val <= 100.0):
                raise ValueError(f"Anisotropy ratio must be between 1 and 100, got {ratio_val}")
            ratio = ratio_val

    # Check top-level axis/ratio conflicts if supplied
    if "axis" in parameters and parameters["axis"] is not None:
        top_axis = str(parameters["axis"]).lower().strip()
        if top_axis != axis:
            raise ValueError(f"Conflicting axis parameters: top-level {top_axis!r} vs anisotropy {axis!r}")
    if "ratio" in parameters and parameters["ratio"] is not None:
        top_ratio = _validate_finite_float(parameters["ratio"], "ratio", positive=True)
        if ratio is None or abs(top_ratio - ratio) > 1e-9:
            raise ValueError(f"Conflicting ratio parameters: top-level {top_ratio} vs anisotropy {ratio}")

    # Variogram validation
    variogram_in = parameters.get("variogram")
    if method == "idw":
        if variogram_in is not None:
            raise ValueError("IDW method rejects non-null variogram")
        normalized_variogram = None
    elif method == "ordinary_kriging":
        if variogram_in is None:
            raise ValueError("Ordinary kriging requires an explicit variogram configuration")
        if not isinstance(variogram_in, Mapping):
            raise ValueError("variogram must be a dictionary/mapping")

        model = variogram_in.get("model")
        if model not in {"spherical", "nested_spherical"}:
            raise ValueError(f"Unsupported typed variogram model: {model!r}")
        range_m = (_validate_finite_float(variogram_in.get("range_m"), "variogram range_m", positive=True)
                   if model == "spherical" else None)
        total_sill = _validate_finite_float(variogram_in.get("total_sill"), "variogram total_sill", positive=True)
        nugget_raw = variogram_in.get("nugget_fraction")
        nugget_fraction = _validate_finite_float(nugget_raw, "variogram nugget_fraction", positive=False, ge_zero=True)
        if nugget_fraction >= 1.0:
            raise ValueError(f"variogram nugget_fraction must be in [0, 1), got {nugget_fraction}")

        evidence = variogram_in.get("evidence")
        if not isinstance(evidence, str) or len(evidence.strip()) < 10:
            raise ValueError("variogram evidence must be a non-empty string of at least 10 characters")

        normalized_variogram = {
            "model": model,
            "range_m": range_m,
            "total_sill": total_sill,
            "nugget_fraction": nugget_fraction,
            "evidence": evidence.strip(),
        }
        if model == "nested_spherical":
            structures = variogram_in.get("structures")
            if variogram_in.get("range_m") is not None or not isinstance(structures, list) or not 2 <= len(structures) <= 5:
                raise ValueError("Nested spherical needs2..5 explicit structures, without a single range_m")
            normalized = []
            for structure in structures:
                if not isinstance(structure, Mapping) or set(structure) != {"range_m", "partial_sill_fraction"}:
                    raise ValueError("Each spherical structure needs range_m and partial_sill_fraction")
                normalized.append(dict(range_m=_validate_finite_float(structure["range_m"], "structure range_m"),
                    partial_sill_fraction=_validate_finite_float(structure["partial_sill_fraction"], "partial_sill_fraction", max_val=1)))
            if abs(sum(s["partial_sill_fraction"] for s in normalized) - 1) > 1e-9:
                raise ValueError("Structure fractions of the non-nugget sill must sum to1")
            normalized_variogram["structures"] = normalized
        elif variogram_in.get("structures") is not None:
            raise ValueError("A single spherical model does not accept nested structures")

    return {
        "cell_size_m": cell_size_m,
        "composite_length_m": composite_length_m,
        "minimum_coverage_fraction": minimum_coverage_fraction,
        "radius_m": radius_m,
        "power": power,
        "minimum_samples": minimum_samples,
        "maximum_samples": maximum_samples,
        "per_hole": per_hole,
        "minimum_holes": minimum_holes,
        "cap": cap,
        "method": method,
        "axis": axis,
        "ratio": ratio,
        "anisotropy": rotated or {"axis": axis, "ratio": ratio},
        "variogram": normalized_variogram,
    }


def prediction_settings(parameters: Mapping[str, Any]) -> dict[str, Any]:
    """Prepare a flat prediction configuration compatible with geostat.predict."""
    settings = estimator_settings(parameters)
    method = settings["method"]
    axis = settings["axis"]
    ratio = settings["ratio"]

    if method == "idw":
        family = "idw_iso" if axis == "iso" else "idw_aniso"
    elif method == "ordinary_kriging":
        family = "ok"
    else:
        raise ValueError(f"Unsupported method: {method}")

    flat: dict[str, Any] = {
        "family": family,
        "axis": axis,
        "ratio": ratio,
        "minimum": settings["minimum_samples"],
        "maximum": settings["maximum_samples"],
        "per_hole": settings["per_hole"],
        "radius_m": settings["radius_m"],
        "power": settings["power"],
    }
    if axis == "rotated":
        flat.pop("axis")
        flat.pop("ratio")
        flat.update(settings["anisotropy"])

    if family == "ok":
        v = settings["variogram"]
        assert v is not None
        flat["model"] = v["model"]
        flat["range_m"] = v["range_m"]
        flat["nugget_fraction"] = v["nugget_fraction"]
        flat["total_sill"] = v["total_sill"]
        if v.get("structures") is not None:
            flat["structures"] = v["structures"]

    return flat


def native_anisotropy(settings):
    if settings["axis"] == "rotated":
        aniso = settings["anisotropy"]
        return (*aniso["rotation"], aniso["semi_ratio"], aniso["minor_ratio"])
    return (90. if settings["axis"] == "x" else 0., 90. if settings["axis"] == "z" else 0.,
            0., settings["ratio"], settings["ratio"])


def render_estimator(root: str | pathlib.Path, parameters: Mapping[str, Any]) -> str:
    """Render a native Surpac estimation Tcl macro string for IDW or OK.

    Validates parameters, substitutes configuration placeholders, performs exact-once
    anisotropy/covariance substitutions, and appends the shared model mask/save tail.
    """
    settings = estimator_settings(parameters)
    root_path = pathlib.Path(root)
    method = settings["method"]
    bearing, plunge, dip, semi_ratio, minor_ratio = native_anisotropy(settings)

    if method == "idw":
        template_file = root_path / "surpac/experiments/deposit_estimate_template.tcl"
        if not template_file.exists():
            raise FileNotFoundError(f"IDW estimate template not found: {template_file}")
        macro = template_file.read_text(encoding="ascii")

        # 1. Base token replacements
        for token, key in [
            ("MINIMUM", "minimum_samples"),
            ("MAXIMUM", "maximum_samples"),
            ("RADIUS", "radius_m"),
            ("PERHOLE", "per_hole"),
            ("POWER", "power"),
            ("CELL", "cell_size_m"),
            ("MINHOLES", "minimum_holes"),
        ]:
            placeholder = f"@{token}@"
            if placeholder not in macro:
                raise ValueError(f"Expected placeholder {placeholder} not found in IDW template")
            macro = macro.replace(placeholder, format(settings[key], ".12g"))

        # 2. Anisotropy exact-once replacements
        axis_1_str = format(bearing, ".12g")
        axis_2_str = format(plunge, ".12g")

        aniso_fields = [
            ("semimajfact", format(semi_ratio, ".12g")),
            ("minorfact", format(minor_ratio, ".12g")),
            ("axis_1", axis_1_str),
            ("axis_2", axis_2_str),
            ("axis_3", format(dip, ".12g")),
        ]
        for field, value in aniso_fields:
            macro, count = re.subn(rf'{field}="[^"\n]*"', f'{field}="{value}"', macro)
            if count != 1:
                raise ValueError(f"Ambiguous or missing anisotropy field in IDW template: {field} (count={count})")

        if "@" in macro:
            raise ValueError("Unresolved placeholders remaining in rendered IDW template")

        return macro

    elif method == "ordinary_kriging":
        ok_file = root_path / "surpac/experiments/ok_template.tcl"
        idw_file = root_path / "surpac/experiments/deposit_estimate_template.tcl"
        if not ok_file.exists():
            raise FileNotFoundError(f"OK estimate template not found: {ok_file}")
        if not idw_file.exists():
            raise FileNotFoundError(f"Deposit estimate template not found: {idw_file}")

        ok_tcl = ok_file.read_text(encoding="ascii")
        idw_tcl = idw_file.read_text(encoding="ascii")

        macro = ok_tcl

        # 1. Adapt to canonical attributes
        canonical_replacements = [
            (r'attname="\\u91d1\\u54c1\\u4f4d"', 'attname="grade"'),
            (r'dist_att="\\u6700\\u8fd1\\u8ddd\\u79bb"', 'dist_att="nearest"'),
            (r'avgdist_att="\\u5e73\\u5747\\u8ddd\\u79bb"', 'avgdist_att="avgdist"'),
            (r'numsam_att="\\u6837\\u54c1\\u6570\\u91cf"', 'numsam_att="n_samples"\n    numdrillhole_att="n_holes"'),
            (r'kgvar_att="p3_kriging_variance"', 'kgvar_att="krigvar"'),
            (r'negative_weights_att="p3_negative_weights"', 'negative_weights_att="negweights"'),
            (r'location="points\.str"', 'location="points1.str"'),
            (r'keep_blocks="N"', 'keep_blocks="Y"'),
        ]
        for pattern, repl in canonical_replacements:
            macro, count = re.subn(pattern, repl, macro)
            if count != 1:
                raise ValueError(f"Ambiguous or missing canonical attribute replacement for {pattern} (count={count})")

        # 2. Constraints: object1/trisolation1 (@DOMAIN@ -> 1)
        macro, count = re.subn(r'@DOMAIN@', '1', macro)
        if count != 2:
            raise ValueError(f"Expected 2 @DOMAIN@ placeholders in OK template, got {count}")

        # 3. Search parameters
        search_fields = [
            ("majordist", format(settings["radius_m"], ".12g")),
            ("minsamples", format(settings["minimum_samples"], ".12g")),
            ("maxsamples", format(settings["maximum_samples"], ".12g")),
            ("max_samp_per_id", format(settings["per_hole"], ".12g")),
        ]
        for field, val in search_fields:
            macro, count = re.subn(rf'{field}="[^"\n]*"', f'{field}="{val}"', macro)
            if count != 1:
                raise ValueError(f"Ambiguous or missing search field in OK template: {field} (count={count})")

        cell_str = format(settings["cell_size_m"], ".12g")
        macro, count = re.subn(r'resolution="[^"\n]*"', f'resolution="{cell_str}, {cell_str}, {cell_str}"', macro)
        if count != 1:
            raise ValueError(f"Ambiguous resolution field in OK template (count={count})")

        # 4. Search anisotropy
        axis = settings["axis"]
        ratio_str = format(semi_ratio, ".12g")
        axis_1_str = format(bearing, ".12g")
        axis_2_str = format(plunge, ".12g")

        macro, count = re.subn(r'axis_1="[^"\n]*"', f'axis_1="{axis_1_str}"', macro)
        if count != 1:
            raise ValueError(f"Ambiguous axis_1 field in OK template (count={count})")
        macro, count = re.subn(r'axis_2="[^"\n]*"', f'axis_2="{axis_2_str}"', macro)
        if count != 1:
            raise ValueError(f"Ambiguous axis_2 field in OK template (count={count})")
        macro, count = re.subn(r'axis_3="[^"\n]*"', f'axis_3="{dip:.12g}"', macro)
        if count != 1:
            raise ValueError("Ambiguous axis_3 field in OK template")

        # 5. Variogram covariance
        v = settings["variogram"]
        assert v is not None
        co_str = format(v["total_sill"] * v["nugget_fraction"], ".12g")
        structures = v.get("structures") or [dict(range_m=v["range_m"], partial_sill_fraction=1.)]
        c1_str = format(v["total_sill"] * (1.0 - v["nugget_fraction"]) * structures[0]["partial_sill_fraction"], ".12g")
        a1_str = format(structures[0]["range_m"], ".12g")

        macro, count = re.subn(r'@NUGGET@', co_str, macro)
        if count != 1:
            raise ValueError(f"Expected 1 @NUGGET@ placeholder in OK template, got {count}")
        macro, count = re.subn(r'@PARTIAL_SILL@', c1_str, macro)
        if count != 1:
            raise ValueError(f"Expected 1 @PARTIAL_SILL@ placeholder in OK template, got {count}")
        macro, count = re.subn(r'@RANGE@', a1_str, macro)
        if count != 1:
            raise ValueError(f"Expected 1 @RANGE@ placeholder in OK template, got {count}")

        macro, count = re.subn(r'@RATIO@', ratio_str, macro)
        if count != 4:
            raise ValueError(f"Expected 4 @RATIO@ placeholders in OK template, got {count}")
        for field in ("minorfact", "minor_ratio1"):
            macro, count = re.subn(rf'{field}="[^"\n]*"', f'{field}="{minor_ratio:.12g}"', macro)
            if count != 1:
                raise ValueError("Ambiguous native minor-axis ratio")

        macro, count = re.subn(r'azimuth1="[^"\n]*"', f'azimuth1="{axis_1_str}"', macro)
        if count != 1:
            raise ValueError(f"Ambiguous azimuth1 field in OK template (count={count})")
        macro, count = re.subn(r'plunge1="[^"\n]*"', f'plunge1="{axis_2_str}"', macro)
        if count != 1:
            raise ValueError(f"Ambiguous plunge1 field in OK template (count={count})")
        macro, count = re.subn(r'dip1="[^"\n]*"', f'dip1="{dip:.12g}"', macro)
        if count != 1:
            raise ValueError(f"Ambiguous dip1 field in OK template (count={count})")
        if len(structures) > 1:
            macro, count = re.subn(r'model="SPHERICAL"', 'model="NESTED SPHERICAL"', macro)
            if count != 1:
                raise ValueError("Ambiguous native variogram model field")
            extra = [f'    numstruct="{len(structures)}"']
            for i, structure in enumerate(structures[1:], 2):
                value = v["total_sill"] * (1 - v["nugget_fraction"]) * structure["partial_sill_fraction"]
                extra.extend([f'    c{i}="{value:.12g}"', f'    a{i}="{structure["range_m"]:.12g}"',
                    f'    azimuth{i}="{bearing:.12g}"', f'    plunge{i}="{plunge:.12g}"', f'    dip{i}="{dip:.12g}"',
                    f'    semi_ratio{i}="{semi_ratio:.12g}"', f'    minor_ratio{i}="{minor_ratio:.12g}"'])
            macro = macro.replace('    dpt0="1"', "\n".join(extra) + '\n    dpt0="1"', 1)

        # 6. Check status and append shared native tail
        tail_marker = 'set status [SclFunction "PARTIAL PERCENTAGES"'
        if tail_marker not in idw_tcl:
            raise ValueError("Shared tail marker not found in deposit estimate template")
        raw_tail = idw_tcl[idw_tcl.index(tail_marker):]
        minholes_str = format(settings["minimum_holes"], ".12g")
        tail = raw_tail.replace("@MINHOLES@", minholes_str)

        status_check = 'if {$status != 0} {error "Native estimator failed: $status"}'
        macro = macro.strip() + "\n\n\n" + status_check + "\n\n\n" + tail

        if "@" in macro:
            raise ValueError("Unresolved placeholders remaining in rendered OK template")

        return macro

    else:
        raise ValueError(f"Unsupported method: {method}")
