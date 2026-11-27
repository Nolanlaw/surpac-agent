"""Versioned engineering contracts using the existing core MCP tools."""

import asyncio
from importlib import import_module
import json

from surpac_bridge.diagnostics import EnvelopeLevel, OperationRejected
from surpac_bridge.operation_registry import OperationSpec
from surpac_bridge.tool_profiles import PHASE3_GROUPS


PHASE3_ROUTE = "phase3"
DRILL_GEOMETRY = "drill_pattern.design_geometry@1"
_TEXT = {"type": "string", "minLength": 1}
_NUMBER = {"type": "number"}
_POSITIVE = {"type": "number", "exclusiveMinimum": 0}
_NONNEGATIVE = {"type": "number", "minimum": 0}
_COUNT = {"type": "integer", "minimum": 1}
_INDEX = {"type": "integer", "minimum": 0}
_BOOLEAN = {"type": "boolean"}
_SHA = {"type": "string", "pattern": "^[a-f0-9]{64}$"}
_PROBABILITY = {"type": "number", "minimum": 0, "maximum": 1}


def _array(items, minimum=0, *, size=None):
    schema = dict(type="array", items=items, minItems=minimum if size is None else size)
    if size is not None:
        schema["maxItems"] = size
    return schema


def _object(required=None, optional=None):
    required = required or {}
    return dict(type="object", properties={**required, **(optional or {})},
                required=list(required), additionalProperties=False)


def _mapping(values):
    return dict(type="object", additionalProperties=values)


def _enum(*values):
    return {"enum": list(values)}


def _nullable(value):
    return {"anyOf": [value, {"type": "null"}]}


_XYZ = _array(_NUMBER, size=3)
_XY = _array(_NUMBER, size=2)
_DIMENSIONS = _array(_POSITIVE, size=3)
_DISCRETIZATION = _array(_COUNT, size=3)
_BOUNDS = _array(_NUMBER, size=6)
_CELL_SIZE = {"anyOf": [_POSITIVE, _DIMENSIONS]}
_TRIANGLE_IDS = _array(_INDEX, size=3)
_MESH = dict(vertices=_array(_XYZ, 3), triangles=_array(_TRIANGLE_IDS, 1))
_GRADE_ROW = dict(sample_id=_TEXT, xyz=_XYZ, grade=_NUMBER)
_SUPPORT = _object(dict(vector_m=_XYZ, points=_COUNT))
_QKNA_SAMPLE = _object(dict(sample_id=_TEXT, xyz=_XYZ, hole_id=_TEXT),
                       dict(grade=_nullable(_NUMBER), support=_SUPPORT))
_DOMAIN_SAMPLE = _object(dict(**_GRADE_ROW, hole_id=_TEXT, domain=_TEXT), dict(support=_SUPPORT))
_BLOCK_GRID = dict(center=_XYZ, size_m=_DIMENSIONS, discretization=_DISCRETIZATION)
_SEARCH = dict(radius=_CELL_SIZE, min_samples=_COUNT, max_samples=_COUNT, max_per_hole=_COUNT)
_STRUCTURE = dict(partial_sill=_POSITIVE, ranges_m=_DIMENSIONS)
_VARIOGRAM = {"oneOf": [
    _object(dict(model=_enum("spherical", "exponential", "gaussian"), nugget=_NONNEGATIVE, **_STRUCTURE),
            dict(rotation_deg=_XYZ)),
    _object(dict(model=_enum("nested_spherical"), nugget=_NONNEGATIVE,
                 structures=_array(_object(_STRUCTURE, dict(rotation_deg=_XYZ)), 2))),
]}
_CONTACT = _object(dict(domains=_array(_TEXT, size=2), triangles=_array(_array(_XYZ, size=3), 1)))
_SWATH_BLOCK = {
    "type": "object",
    "properties": dict(block_id=_TEXT, xyz=_XYZ, volume_m3=_POSITIVE, ok=_nullable(_NUMBER),
                       idw=_nullable(_NUMBER), nn=_nullable(_NUMBER)),
    "required": ["block_id", "xyz", "volume_m3", "ok", "idw", "nn"],
}
_NSR_BLOCK = _object(dict(block_id=_TEXT, volume_m3=_POSITIVE, grades=_mapping(_NONNEGATIVE)),
                     dict(bounds=_BOUNDS, density_t_per_m3=_nullable(_POSITIVE)))
_COMMERCIAL = _object(dict(price_per_payable_unit=_NONNEGATIVE, recovery=_PROBABILITY, payable_fraction=_PROBABILITY,
                           smelter_deduction_per_recovered_unit=_NONNEGATIVE,
                           grade_to_metal_units_per_tonne=_POSITIVE, metal_unit=_TEXT))
_EVIDENCE = _object(dict(evidence_id=_TEXT, role=_TEXT, content={}),
                     dict(depends_on=_array(_TEXT), original_reference=_TEXT, recorded_by=_TEXT, recorded_at=_TEXT,
                          expected_sha256=_SHA))
_WALL = _object(dict(section_id=_TEXT, toe=_XYZ, crest=_XYZ, berm_edge=_XYZ))
_SECTOR = _object(dict(sector_id=_TEXT, from_azimuth_deg=_NONNEGATIVE, to_azimuth_deg=_NONNEGATIVE,
                       max_slope_deg=_NONNEGATIVE, min_berm_width_m=_POSITIVE, max_bench_height_m=_POSITIVE))
_ROAD = _object(dict(road_id=_TEXT, centerline=_array(_XYZ, 2)))
_RING = _array(_XY, 3)
_POLYGON = {"anyOf": [_RING, _object(dict(exterior=_RING), dict(holes=_array(_RING)))]}
_SURVEYED_HOLE = _object(dict(hole_id=_TEXT), dict(collar_xyz=_nullable(_XYZ), toe_xyz=_nullable(_XYZ)))
_DRILL_COMMON = dict(hole_prefix=_TEXT, surveyed_holes=_array(_SURVEYED_HOLE),
                     collar_tolerance_m=_NONNEGATIVE, toe_tolerance_m=_NONNEGATIVE)
_DRILL_BENCH = _object(
    dict(mode=_enum("bench_grid"), polygon_xy=_POLYGON, row_spacing_m=_POSITIVE, hole_spacing_m=_POSITIVE,
         bench_toe_z=_NUMBER),
    dict(**_DRILL_COMMON, bench_top_z=_NUMBER, surface_dtm=_object(_MESH), bearing_deg=_NUMBER,
         pattern=_enum("rectangular", "staggered"), subdrill_m=_NONNEGATIVE,
         dip_deg=dict(type="number", minimum=-90, maximum=-10), azimuth_deg=_NUMBER),
)
_DRILL_BENCH["oneOf"] = [{"required": ["bench_top_z"]}, {"required": ["surface_dtm"]}]
_DRILL_FAN = _object(
    dict(mode=_enum("ring_fan"), pivot_xyz=_XYZ, ring_azimuth_deg=_NUMBER, start_angle_deg=_NUMBER,
         end_angle_deg=_NUMBER),
    dict(**_DRILL_COMMON, angle_step_deg=_POSITIVE, hole_count=_COUNT,
         target_radius_m=_POSITIVE, target_lengths_m=_array(_POSITIVE, 1)),
)
_DRILL_FAN["allOf"] = [
    {"oneOf": [{"required": ["angle_step_deg"]}, {"required": ["hole_count"]}]},
    {"oneOf": [{"required": ["target_radius_m"]}, {"required": ["target_lengths_m"]}]},
]
_NODE = _object(dict(node_id=_TEXT, xyz=_XYZ))
_SEGMENT = _object(dict(segment_id=_TEXT, from_node=_TEXT, to_node=_TEXT, kind=_TEXT,
                        width_m=_POSITIVE, height_m=_POSITIVE), dict(centerline=_array(_XYZ, 2)))
_CRITERIA = _object(dict(max_grade_pct=_nullable(_NONNEGATIVE), min_turn_radius_m=_nullable(_POSITIVE),
                         min_width_m=_POSITIVE, min_height_m=_POSITIVE))
_TURN = _object(dict(node_id=_TEXT, segments=_array(_TEXT, size=2), min_turn_radius_m=_POSITIVE))
_STOPE_BLOCK = {
    "type": "object",
    "properties": dict(block_id=_TEXT, bounds=_BOUNDS, nsr_per_t=_NUMBER, density_t_per_m3=_nullable(_POSITIVE)),
    "required": ["block_id", "bounds", "nsr_per_t"],
}
_STOPE = _object(dict(stope_id=_TEXT, target_block_ids=_array(_TEXT, 1), **_MESH))
_SOURCE_RECORD = dict(source_ref=_TEXT, source_sha256=_SHA)
_BLAST_HOLE = {
    "type": "object",
    "properties": dict(hole_id=_TEXT, row_index=_INDEX, col_index=_INDEX, collar_xyz=_XYZ, toe_xyz=_XYZ,
                       geometric_length_m=_POSITIVE),
    "required": ["hole_id", "row_index", "col_index", "collar_xyz", "toe_xyz", "geometric_length_m"],
}
_VIBRATION_SITE = _object(dict(site_id=_TEXT, distance_m=_POSITIVE, usbm_k=_POSITIVE,
                               usbm_beta=_POSITIVE, ppv_limit_mm_s=_POSITIVE))
_BLAST_PACKAGE = _object(dict(
    payload=_object(dict(package_id=_TEXT), dict(
        project_id=_TEXT,
        proposal_sha256=_SHA,
        approval_status=_TEXT,
        engineer=_object(optional=dict(name=_TEXT, license_id=_TEXT, licensing_authority=_TEXT, signed_at=_TEXT)),
        source_holes=_array(_object(dict(hole_id=_TEXT), _SOURCE_RECORD)),
        bmm=_array(_object(dict(monitor_id=_TEXT), dict(**_SOURCE_RECORD, before_survey_id=_TEXT, after_survey_id=_TEXT,
                                                        before_xyz=_XYZ, after_xyz=_XYZ, displacement_m=_XYZ))),
        survey_deviations=_array(_object(dict(hole_id=_TEXT), dict(**_SOURCE_RECORD, survey_id=_TEXT, deviation_m=_XYZ))),
    )),
    signature=_object(dict(key_id=_TEXT, signature_b64=_TEXT)),
))
_STATION = _object(dict(station_id=_TEXT, fixed=_BOOLEAN), dict(xyz=_XYZ))
_OBSERVATION_FIELDS = dict(observation_id=_TEXT, from_station=_TEXT, to_station=_TEXT,
                           dx=_NUMBER, dy=_NUMBER, dz=_NUMBER)
_OBSERVATION = {"oneOf": [_object(dict(**_OBSERVATION_FIELDS, sigma_m=_DIMENSIONS)),
                          _object(dict(**_OBSERVATION_FIELDS, covariance_m2=_array(_XYZ, size=3)))]}
_ARTIFACT_PIN = _object(dict(sha256=_SHA, bytes=_COUNT))
_ATLAS_ARTIFACTS = _mapping(_object(dict(autoplot_dwf=_ARTIFACT_PIN, review_pdf=_ARTIFACT_PIN, editable_cdr=_ARTIFACT_PIN)))

_GSLIB_GEOEAS = dict(data_file=_TEXT, output_file=_TEXT, debug_file=_TEXT, trim=_array(_NUMBER, size=2))
_GSLIB_GRID = _object(dict(counts=_DISCRETIZATION, first_center=_XYZ, cell_size_m=_DIMENSIONS))
_GSLIB_SEARCH = _object(dict(min_samples=_INDEX, max_samples=_COUNT, radii_m=_DIMENSIONS, angles_deg=_XYZ))
_GSLIB_STRUCTURE = dict(model=_enum("spherical", "exponential", "gaussian"), ranges_m=_DIMENSIONS, angles_deg=_XYZ)
_GSLIB_VARIOGRAM = _object(dict(nugget=_NONNEGATIVE,
                               structures=_array(_object(dict(**_GSLIB_STRUCTURE, partial_sill=_POSITIVE)), 1)))
_MATRIX = _array(_array(_NUMBER, 2), 2)
_SOFT_DATA = dict(file=_TEXT, columns=_array(_INDEX, 4))
_INDICATORS = dict(thresholds=_array(_NUMBER, 1), global_cdf=_array(_PROBABILITY, 1),
                   variograms=_array(_GSLIB_VARIOGRAM, 1))
_SIMULATION = dict(**_GSLIB_GEOEAS, grid=_GSLIB_GRID, search=_GSLIB_SEARCH,
                   seed=_COUNT, realizations=_COUNT, max_simulated_neighbors=_COUNT,
                   value_limits=_array(_NUMBER, size=2))
_PROGRAM_SCHEMAS = {
    "NSCORE": _object(dict(data_file=_TEXT, output_file=_TEXT, transform_file=_TEXT,
                           value_column=_COUNT, weight_column=_INDEX, trim=_array(_NUMBER, size=2)),
                      dict(reference_distribution=_object(dict(file=_TEXT, columns=_array(_INDEX, size=2))))),
    "IK3D": _object(dict(**_GSLIB_GEOEAS, columns=_array(_INDEX, size=4), grid=_GSLIB_GRID,
                         search=_GSLIB_SEARCH, **_INDICATORS),
                    dict(soft_data=_object(_SOFT_DATA), ordinary=_BOOLEAN)),
    "COKB3D": _object(dict(**_GSLIB_GEOEAS, columns=_array(_INDEX, 5), grid=_GSLIB_GRID, search=_GSLIB_SEARCH,
                           discretization=_DISCRETIZATION, secondary_max_samples=_COUNT, secondary_radii_m=_DIMENSIONS,
                           means=_array(_NUMBER, 2), nugget_matrix=_MATRIX,
                           structures=_array(_object(dict(**_GSLIB_STRUCTURE, sill_matrix=_MATRIX)), 1)),
                      dict(kriging_type=_enum(0, 1, 2))),
    "SGSIM": _object(dict(**_SIMULATION, columns=_array(_INDEX, size=5),
                          variogram=_GSLIB_VARIOGRAM, transform_file=_TEXT), dict(ordinary=_BOOLEAN)),
    "SISIM": _object(dict(**_SIMULATION, columns=_array(_INDEX, size=4),
                          indicator=_object(_INDICATORS, dict(soft_data=_object(dict(**_SOFT_DATA, max_samples=_COUNT))))),
                     dict(ordinary=_BOOLEAN)),
}

_OPERATIONS = {
    "geostat.declustering@1": ("geostat_advanced", "cell_declustering",
        "Scan shifted 3D cells for a declustered grade mean and unit-sum sample weights.",
        _object(dict(samples=_array(_object(_GRADE_ROW), 1), cell_sizes=_array(_CELL_SIZE, 1)),
                dict(offsets=_array(_array(_PROBABILITY, size=3), 1), origin=_XYZ, selection=_enum("minimum", "maximum")))),
    "geostat.qkna@1": ("geostat_advanced", "compute_qkna",
        "Compare block-support ordinary kriging searches with signed multiplier and covariance checks.",
        _object(dict(samples=_array(_QKNA_SAMPLE), block=_object(_BLOCK_GRID), variogram=_VARIOGRAM,
                     neighborhoods=_array(_object(dict(candidate_id=_TEXT, **_SEARCH), dict(rotation_deg=_XYZ)), 1)))),
    "geostat.multi_domain_estimate@1": ("geostat_advanced", "estimate_multi_domain",
        "Estimate OK, IDW and NN by domain and report borrowing across mapped contacts.",
        _object(dict(samples=_array(_DOMAIN_SAMPLE), blocks=_array(_object(dict(block_id=_TEXT, domain=_TEXT, **_BLOCK_GRID)), 1),
                     variogram=_VARIOGRAM, neighborhood=_object(_SEARCH, dict(rotation_deg=_XYZ))),
                dict(boundary_mode=_enum("hard", "soft"), soft_boundary_m=_POSITIVE,
                     contacts=_array(_CONTACT, 1), idw_power=_POSITIVE))),
    "geostat.swath_4curve@1": ("geostat_advanced", "swath_validation_4curve",
        "Validate four X/Y/Z swath curves using separate assay and block denominators.",
        _object(dict(blocks=_array(_SWATH_BLOCK), composites=_array(_object(_GRADE_ROW)), slice_size_m=_CELL_SIZE),
                dict(origin=_XYZ, threshold_pct=_NONNEGATIVE))),
    "geostat.gslib_plan@1": ("gslib_contracts", None,
        "Build source-dialect NSCORE, IK3D, COKB3D, SGSIM or SISIM parameter text and SHA-256.",
        {"oneOf": [_object(dict(program=_enum(program), parameters=schema))
                   for program, schema in _PROGRAM_SCHEMAS.items()]}),
    "geostat.verify_normal_score@1": ("gslib_contracts", "normal_score_transform_verify",
        "Check normal-score monotonicity, quantiles and inverse transform on observed support.",
        _object(dict(values=_array(_NUMBER, 1)),
                dict(weights=_array(_POSITIVE, 1), native_scores=_array(_NUMBER, 1), tolerance=_POSITIVE))),
    "geostat.verify_indicator_order@1": ("gslib_contracts", "verify_indicator_order_relations",
        "Detect CDF order and bounds violations and compute bounded isotonic corrections.",
        _object(dict(thresholds=_array(_NUMBER, 1), probabilities=_array(_array(_NUMBER, 1), 1)))),
    "geostat.verify_lmc@1": ("gslib_contracts", "verify_lmc_positive_definite",
        "Check structure-wise LMC eigenvalues for symmetry and positive semidefiniteness.",
        _object(dict(matrices=_array(_MATRIX, 1)), dict(tolerance=_POSITIVE))),
    "geostat.summarize_simulations@1": ("gslib_contracts", "summarize_conditional_simulations",
        "Summarize fixed-seed realization arrays and compare a supplied replay.",
        _object(dict(realizations=_array(_array(_nullable(_NUMBER), 1), 1), seed=_COUNT, program=_enum("SGSIM", "SISIM")),
                dict(repeated_realizations=_array(_array(_nullable(_NUMBER), 1), 1)))),
    "resource.compute_nsr@1": ("resource_audit", "compute_block_nsr",
        "Calculate multi-metal block NSR with explicit commercial terms and density denominators.",
        _object(dict(blocks=_array(_NSR_BLOCK, 1), terms=_mapping(_COMMERCIAL), currency=_TEXT))),
    "resource.audit_bundle@1": ("resource_audit", "build_resource_audit_bundle",
        "Seal an unapproved JSON and Markdown resource evidence bundle with lineage and CP sign-off.",
        _object(dict(evidence=_array(_EVIDENCE), standards=_array(_enum("JORC_2012", "JORC_2026_DRAFT",
                                                                      "GBT_17766_2020"), 1), project_id=_TEXT),
                dict(missing_evidence=_array(_TEXT)))),
    "openpit.verify_design@1": ("mining_engineering", "verify_pit_design",
        "Verify surveyed bench profiles, haul-road geometry and rim clipping against a surface TIN.",
        _object(dict(wall_sections=_array(_WALL, 1), geotechnical_sectors=_array(_SECTOR, 1),
                     roads=_array(_ROAD, 1), pit_rim=_array(_XYZ, 3), surface_dtm=_object(_MESH),
                     pit_origin=_XYZ, max_grade_pct=_NONNEGATIVE, min_turn_radius_m=_POSITIVE),
                dict(clip_tolerance_m=_POSITIVE))),
    "openpit.solve_dump@1": ("mining_engineering", "solve_dump_lifts",
        "Integrate inward-offset dump sections and solve for the height of the final lift.",
        _object(dict(base_polygon=_POLYGON, target_volume_m3=_POSITIVE, lift_height_m=_POSITIVE,
                     slope_deg=_POSITIVE, berm_width_m=_NONNEGATIVE), dict(volume_tolerance_m3=_POSITIVE, max_lifts=_COUNT))),
    "underground.verify_network@1": ("mining_engineering", "verify_underground_network",
        "Check underground network connectivity, grades, bend radii and surveyed clearance.",
        _object(dict(nodes=_array(_NODE, 2), segments=_array(_SEGMENT, 1), criteria=_mapping(_CRITERIA)),
                dict(required_turns=_array(_TURN)))),
    "underground.evaluate_stope_nsr@1": ("stope_evaluation", "evaluate_nsr_stopes",
        "Clip NSR source blocks to SSO solids and evaluate density-supported dilution, recovery and pillars.",
        _object(dict(blocks=_array(_STOPE_BLOCK, 1), stopes=_array(_STOPE, 1), nsr_cutoff_per_t=_NUMBER),
                dict(required_pillar_m=_POSITIVE, tolerance_m=_POSITIVE))),
    DRILL_GEOMETRY: ("drill_pattern_geometry", "design_drill_pattern_geometry",
        "Generate metre-XYZ bench grids or ring fans and compare measured endpoints. "
        "The ring azimuth is the plane normal and fan angles increase upward from its right-hand strike.",
        {"oneOf": [_DRILL_BENCH, _DRILL_FAN]}),
    "blast.draft_proposal@1": ("blast_engineering", "draft_blast_proposal",
        "Draft an explicitly unapproved bench blasting engineering proposal (timing, USBM 8 ms W_max/PPV, "
        "Kuz-Ram fragmentation and compliance checks) awaiting licensed blaster review and Ed25519 sign-off.",
        _object(
            dict(holes=_array(_BLAST_HOLE, 1), burden_m=_POSITIVE, spacing_m=_POSITIVE, bench_height_m=_POSITIVE,
                 hole_diameter_mm=_POSITIVE, stemming_m=_NONNEGATIVE, bulk_product_density_g_cm3=_POSITIVE,
                 rock_density_t_per_m3=_POSITIVE),
            dict(subdrill_m=_NONNEGATIVE, pattern=_enum("rectangular", "staggered"),
                 water_present=_BOOLEAN, water_resistant_product=_BOOLEAN,
                 drilling_deviation_m=_NONNEGATIVE, relative_weight_strength=_POSITIVE, rock_factor_a=_POSITIVE,
                 firing_pattern=_enum("row_by_row", "v_cut", "echelon", "diagonal_regular", "diagonal_zigzag"),
                 hole_delay_ms=_INDEX, row_delay_ms=_INDEX, base_delay_ms=_INDEX, downhole_delay_ms=_INDEX,
                 deck_count=_COUNT, vibration_sites=_array(_VIBRATION_SITE),
                 package_id=_nullable(_TEXT), project_id=_nullable(_TEXT), product_name=_TEXT),
        )),
    "blast.audit_approved@1": ("blast_evidence", "audit_approved_blast_package",
        "Audit signed package metadata, source hole IDs and BMM survey evidence.",
        _object(dict(package=_BLAST_PACKAGE, trusted_public_keys=_mapping(_TEXT)),
                dict(displacement_tolerance_m=_POSITIVE))),
    "solid.inspect_topology@1": ("solid_topology", "inspect_solid_topology",
        "Inspect oriented triangular shells, vertex fans, self-intersection, voids and genus.",
        _object(_MESH, dict(tolerance_m=_POSITIVE))),
    "solid.loft_sections@1": ("solid_lofting", "loft_geological_sections",
        "Loft ordered XYZ polygon sections into a triangular mesh and inspect its topology.",
        _object(dict(sections=_array(_array(_XYZ, 3), 2)),
                dict(cap_ends=_BOOLEAN, resample_points=_nullable(dict(type="integer", minimum=3)),
                     tolerance_m=_POSITIVE))),
    "solid.repair_mesh@1": ("solid_lofting", "repair_triangular_mesh",
        "Weld vertices, orient shells and optionally cap holes, with before and after topology reports.",
        _object(_MESH, dict(weld_tolerance_m=_POSITIVE, close_holes=_BOOLEAN))),
    "survey.adjust_3d@1": ("survey_3d_and_plotting", "adjust_survey_network_3d",
        "Adjust a weighted 3D survey network with independent geometric and statistical dispositions.",
        _object(dict(stations=_array(_STATION, 1), observations=_array(_OBSERVATION, 1),
                     horizontal_datum=_TEXT, vertical_datum=_TEXT), dict(confidence=_PROBABILITY))),
    "plotting.plan_batch_atlas@1": ("survey_3d_and_plotting", "plan_batch_section_atlas",
        "Plan parallel section sheets and verify exported DWF, PDF and CDR inputs for a geo-icd handoff.",
        _object(dict(corridor_bounds=_array(_NUMBER, size=4), azimuth_deg=_NUMBER, spacing_m=_POSITIVE,
                     scale=_POSITIVE, template_id=_TEXT, spatial_reference={"type": "object"}, output_dir=_TEXT),
                dict(handoff_artifacts=_ATLAS_ARTIFACTS))),
}


def phase3_operations(profile):
    groups = PHASE3_GROUPS[profile]
    for op_id, (_, _, description, schema) in _OPERATIONS.items():
        group = op_id.split(".")[0]
        if group in groups:
            yield OperationSpec(op_id, group, description, schema, (), (), PHASE3_ROUTE,
                                EnvelopeLevel.L2_COMPILED_IR, wrapped_params=False)


def _run(op_id, parameters, root):
    module, function, _, _ = _OPERATIONS[op_id]
    implementation = import_module(f"surpac_bridge.{module}")
    json.dumps(parameters, allow_nan=False)
    if function is None:
        program = parameters["program"]
        function = f"build_gslib_{program.lower()}_spec"
        parameters = parameters["parameters"]
        if program == "SISIM":
            function = "build_gslib_sgsim_spec"
            parameters = dict(parameters, program="SISIM")
    elif op_id == "plotting.plan_batch_atlas@1":
        parameters = dict(parameters, root=root)
    computed = getattr(implementation, function)(**parameters)
    json.dumps(computed, allow_nan=False)
    return computed


async def run_phase3(op_id, parameters, root):
    try:
        return await asyncio.to_thread(_run, op_id, parameters, root)
    except OperationRejected:
        raise
    except ImportError as issue:
        raise OperationRejected("SURPAC_E410_SCIENTIFIC_RUNTIME", "The local engineering runtime is unavailable.") from issue
    except (ValueError, TypeError, KeyError, ArithmeticError) as issue:
        raise OperationRejected("SURPAC_E422_ENGINEERING_INPUT", str(issue)) from issue
