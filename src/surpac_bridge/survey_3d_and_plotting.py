"""3D survey control adjustment and georeferenced section-atlas planning."""

from math import ceil, cos, radians, sin
from pathlib import Path, PurePosixPath

import numpy as np
from shapely.geometry import LineString, box
from scipy.stats import chi2

from . import geo_icd
from .phase3_inputs import finite, identifier, index_rows, positive, provenance, vector


def _prior_cholesky(row):
    if ("covariance_m2" in row) == ("sigma_m" in row):
        raise ValueError("Supply exactly one observation covariance or XYZ standard-deviation vector")
    if "sigma_m" in row:
        return np.diag(vector(row["sigma_m"], "observation standard deviation", check=positive))
    if len(row["covariance_m2"]) != 3:
        raise ValueError("Observation covariance must be a 3x3 matrix")
    matrix = np.array([vector(values, "observation covariance") for values in row["covariance_m2"]])
    scale = np.max(np.abs(matrix))
    if np.max(np.abs(matrix-matrix.T)) > 1e-12*scale:
        raise ValueError("Observation covariance must be symmetric")
    try:
        return np.linalg.cholesky((matrix+matrix.T)/2)
    except np.linalg.LinAlgError as failure:
        raise ValueError("Observation covariance must be positive definite") from failure


def adjust_survey_network_3d(stations, observations, *, horizontal_datum, vertical_datum, confidence=0.95):
    """Whiten delta-XYZ observations and fit a fixed/free station control network."""
    horizontal = identifier(horizontal_datum, "horizontal datum")
    vertical = identifier(vertical_datum, "vertical datum")
    confidence = finite(confidence, "confidence", minimum=0, maximum=1)
    if not 0 < confidence < 1:
        raise ValueError("Confidence must lie strictly between zero and one")
    indexed = index_rows(stations, "station_id")
    observed = index_rows(observations, "observation_id")
    if not indexed or not observed:
        raise ValueError("Supply stations and observations")
    known = {}
    unknown = {}
    free = {}
    for key, row in indexed.items():
        fixed = row["fixed"]
        if not isinstance(fixed, bool):
            raise ValueError("Station fixed flag must be Boolean")
        if fixed:
            known[key] = np.array(vector(row["xyz"], "fixed station xyz"))
        else:
            free[key] = len(free)*3
            if "xyz" in row:
                unknown[key] = np.array(vector(row["xyz"], "initial station xyz"))
    local_origin = next(iter(known.values()), np.zeros(3))
    base = {key: known[key] if key in known else unknown.get(key, local_origin) for key in indexed}

    rows, cols = 3*len(observed), 3*len(free)
    weighted_design = np.zeros((rows, cols))
    weighted_deltas = np.empty(rows)
    design = np.zeros_like(weighted_design)
    deltas = np.empty_like(weighted_deltas)
    xyz_eye = np.eye(3)
    for i, row in enumerate(observed.values()):
        start, end = row["from_station"], row["to_station"]
        if start == end or start not in indexed or end not in indexed:
            raise ValueError("Each observation joins two distinct known station IDs")
        b = slice(3*i, 3*(i+1))
        for key, sign in ((start, -1), (end, 1)):
            if key in free:
                axis = free[key]
                design[b, axis:axis+3] += sign*xyz_eye
        delta = np.array([finite(row[key], key) for key in ("dx", "dy", "dz")])
        deltas[b] = delta - (base[end]-base[start])
        lower = _prior_cholesky(row)
        weighted_design[b, :] = np.linalg.solve(lower, design[b, :])
        weighted_deltas[b] = np.linalg.solve(lower, deltas[b])

    u, singular, vh = np.linalg.svd(weighted_design, full_matrices=False)
    threshold = max(weighted_design.shape) * np.finfo(float).eps * singular[0] if len(singular) else 0.0
    rank = int(np.sum(singular > threshold))
    geometric_ready = rank == cols
    whitened_basis = u[:, :rank]
    inverse = vh[:rank, :].T/singular[:rank]
    solution = inverse @ (whitened_basis.T @ weighted_deltas)
    whitened_residual = weighted_design @ solution - weighted_deltas
    residual = design @ solution - deltas
    redundancy = np.clip(1 - np.sum(whitened_basis**2, axis=1), 0, 1)
    dof = rows-rank
    statistic = float(whitened_residual @ whitened_residual)
    posterior_factor = statistic / dof if dof else None
    alpha = (1-confidence)/2
    critical = chi2.ppf([alpha, 1-alpha], dof).tolist() if dof else None
    statistical_pass = bool(critical[0] <= statistic <= critical[1]) if critical is not None else None
    prior_covariance = inverse @ inverse.T if geometric_ready else None
    posterior_covariance = prior_covariance*posterior_factor if posterior_factor is not None and geometric_ready else None
    station_results = {}
    for key in indexed:
        if key in known:
            coordinates = known[key].tolist()
        elif geometric_ready:
            axis = free[key]
            coordinates = (base[key]+solution[axis:axis+3]).tolist()
        else:
            coordinates = None
        station_results[key] = dict(fixed=key in known, xyz=coordinates)
    observation_results = [dict(observation_id=key,
                                residual_xyz_m=residual[3*i:3*i+3].tolist(),
                                standardized_innovations=whitened_residual[3*i:3*i+3].tolist(),
                                redundancy_number=redundancy[3*i:3*i+3].tolist())
                           for i, key in enumerate(observed)]
    return dict(horizontal_datum=horizontal, vertical_datum=vertical, stations=station_results,
                covariance_parameter_order=[f"{key}/{axis}" for key in free for axis in "xyz"],
                prior_coordinate_covariance_m2=prior_covariance.tolist() if geometric_ready else None,
                posterior_coordinate_covariance_m2=posterior_covariance.tolist() if posterior_covariance is not None else None,
                observations=observation_results, degrees_of_freedom=dof, observation_components=rows,
                rank=rank, rank_deficiency=cols-rank, singular_values=singular.tolist(),
                singular_value_threshold=threshold, posterior_unit_weight_variance=posterior_factor,
                chi_square=dict(confidence=confidence, statistic=statistic, critical_interval=critical),
                geometric_writeback_ready=geometric_ready, statistical_pass=statistical_pass,
                provenance=provenance("whitened XYZ differences, SVD and two-sided chi-square",
                                      stations=stations, observations=observations,
                                      horizontal_datum=horizontal, vertical_datum=vertical, confidence=confidence))


_ARTIFACT_FORMATS = {
    "autoplot_dwf": ("dwf", "binary"),
    "review_pdf": ("pdf", "binary"),
    "editable_cdr": ("cdr", "binary"),
}


def _atlas_manifest(root, spatial_reference, sections, handoff_artifacts):
    expected = {row["section_id"] for row in sections}
    if set(handoff_artifacts) != expected:
        raise ValueError("Supply pinned deliveries for every planned section")
    units = []
    for row in sections:
        identifier = row["section_id"]
        artifacts = handoff_artifacts[identifier]
        if set(artifacts) != _ARTIFACT_FORMATS.keys():
            raise ValueError("Each section handoff requires its DWF, PDF and CDR")
        files = []
        for role, (_, encoding) in _ARTIFACT_FORMATS.items():
            artifact = artifacts[role]
            files.append(dict(role=role, path=row["planned_files"][role], sha256=artifact["sha256"],
                              bytes=artifact["bytes"], encoding=encoding))
        units.append(dict(unit_id=identifier, kind="section_atlas", files=files, identity_crosswalk_ref=None,
                          geometry_checks=dict(closed=None, self_intersections=None, non_manifold_vertices=None,
                                               signed_volume_m3=None)))
    fields = dict(spatial_reference=spatial_reference, atomic_units=units,
                  missing_evidence=["Consumer counts, position error and reopened artifact fingerprints"],
                  execution_mode=geo_icd.OFFLINE_SCOPE)
    return geo_icd.make_manifest(root, **fields), fields


def plan_batch_section_atlas(corridor_bounds, azimuth_deg, spacing_m, *, scale, template_id,
                             spatial_reference, output_dir, root=None, handoff_artifacts=None):
    """Plan clipped parallel AUTOPLOT sections and a SHA-pinned geo-icd handoff."""
    minimum_x, minimum_y, maximum_x, maximum_y = vector(corridor_bounds, "corridor bounds", size=4)
    if not minimum_x < maximum_x or not minimum_y < maximum_y:
        raise ValueError("A section corridor requires nonzero ordered XY extents")
    azimuth = finite(azimuth_deg, "section azimuth") % 360
    spacing = positive(spacing_m, "section spacing")
    denominator = positive(scale, "scale denominator")
    template = identifier(template_id, "template ID")
    reference = geo_icd.SpatialReference.model_validate(spatial_reference)
    if reference.xy_unit != "metre" or reference.z_unit != "metre":
        raise ValueError("Section geometry and plotting scale require metre XY and Z units")
    normalized_reference = reference.model_dump()
    base = Path.cwd() if root is None else Path(root)
    geo_icd.project_file(base, output_dir)
    output = PurePosixPath(output_dir)

    direction = np.array([sin(radians(azimuth)), cos(radians(azimuth))])
    direction[np.abs(direction) < 1e-14] = 0
    normal = np.array([direction[1], -direction[0]])
    bounds = box(minimum_x, minimum_y, maximum_x, maximum_y)
    origin = np.array([minimum_x, minimum_y])
    relative_corners = np.array(bounds.exterior.coords[:-1])-origin
    station_range = relative_corners @ normal
    length_range = relative_corners @ direction
    stations = float(np.ptp(station_range))
    count = ceil(stations/spacing)
    if count > 10000:
        raise ValueError("The corridor needs more than 10,000 section sheets")
    first_station = min(station_range)+(stations-(count-1)*spacing)/2
    span = max(1.0, float(np.ptp(length_range)))
    sections = []
    for i in range(count):
        chainage = float(first_station+i*spacing)
        anchor = origin+chainage*normal
        line = LineString([anchor+(min(length_range)-span)*direction, anchor+(max(length_range)+span)*direction])
        clipped = line.intersection(bounds)
        if clipped.geom_type != "LineString" or clipped.length <= 0:
            raise ValueError("A planned section cannot be represented by a nonzero corridor line")
        coordinates = sorted(clipped.coords, key=lambda point: (np.asarray(point)-origin) @ direction)
        section_id = f"section-{i+1:04d}"
        paths = {role: (output / f"{section_id}.{ext}").as_posix()
                 for role, (ext, _) in _ARTIFACT_FORMATS.items()}
        sections.append(dict(section_id=section_id, station_m=chainage,
                             from_xy=list(coordinates[0]), to_xy=list(coordinates[-1]),
                             section_length_m=clipped.length, plotted_width_mm=1000*clipped.length/denominator,
                             planned_files=paths,
                             autoplot=dict(command="AUTOPLOT", drawing="section_plus_plan_strip",
                                           planned_native_dwf=paths["autoplot_dwf"]),
                             pdf=dict(input_role="autoplot_dwf", planned_path=paths["review_pdf"]),
                             coreldraw=dict(input_role="review_pdf", planned_path=paths["editable_cdr"],
                                            check_editable_vectors=True)))
    handoff = dict(schema="geo-icd/v1", status="AWAITING_EXPORTED_ARTIFACTS",
                   consumer_receipt_required=list(geo_icd.RECEIPT_REQUIRED))
    if handoff_artifacts is not None:
        if root is None:
            raise ValueError("Bind an owned project root to inspect exported artifacts")
        manifest, fields = _atlas_manifest(base, normalized_reference, sections, handoff_artifacts)
        handoff.update(status="VERIFIED_EXPORT_INPUTS", manifest=manifest, export_fields=fields)
    return dict(schema="surpac-section-atlas-plan/v1", sections=sections, section_count=len(sections),
                spacing_m=spacing, azimuth_deg=azimuth, scale_denominator=denominator,
                spatial_reference=normalized_reference, handoff=handoff,
                template=dict(template_id=template, title_block_required=True, legend_required=True,
                              north_arrow=dict(reference="grid north", grid_north_azimuth_deg=0.0,
                                               target="plan strip")),
                provenance=provenance("parallel planes clipped to an XY corridor rectangle",
                                      corridor_bounds=corridor_bounds, azimuth_deg=azimuth, spacing_m=spacing,
                                      scale=denominator, template_id=template, spatial_reference=normalized_reference,
                                      output_dir=output_dir, handoff_artifacts=handoff_artifacts))
