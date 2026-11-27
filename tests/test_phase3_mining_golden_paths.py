"""Phase 3 analytical fixtures, strict evidence checks and MCP acceptance."""

from base64 import b64encode
from copy import deepcopy
from hashlib import sha256
from itertools import product
import json
from math import cos, exp, pi, sin
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from jsonschema import Draft202012Validator
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "src")]
from agent_mcp import AgentMCP
from surpac_bridge.diagnostics import OperationRejected
from surpac_bridge.geostat_advanced import (
    build_gslib_cokb3d_spec, build_gslib_ik3d_spec, build_gslib_nscore_spec, build_gslib_sgsim_spec,
    build_resource_audit_bundle, cell_declustering, compute_block_nsr, compute_qkna, estimate_multi_domain,
    normal_score_transform_verify, summarize_conditional_simulations, swath_validation_4curve,
    verify_indicator_order_relations, verify_lmc_positive_definite,
)
from surpac_bridge.mining_engineering import (
    audit_approved_blast_package, evaluate_nsr_stopes, solve_dump_lifts, verify_pit_design, verify_underground_network,
)
from surpac_bridge.solid_topology import inspect_solid_topology
from surpac_bridge.survey_3d_and_plotting import adjust_survey_network_3d, plan_batch_section_atlas


def packed(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def sample(key, x, grade, **fields):
    return dict(sample_id=key, xyz=[x, 0.0, 0.0], grade=grade, **fields)


def cube(bounds):
    x, y, z, xx, yy, zz = bounds
    return dict(
        vertices=[[x,y,z],[xx,y,z],[xx,yy,z],[x,yy,z],[x,y,zz],[xx,y,zz],[xx,yy,zz],[x,yy,zz]],
        triangles=[[0,2,1],[0,3,2],[4,5,6],[4,6,7],[0,1,5],[0,5,4],[1,2,6],[1,6,5],
                   [2,3,7],[2,7,6],[3,0,4],[3,4,7]],
    )


TETRAHEDRON = dict(vertices=[[0,0,0],[1,0,0],[0,1,0],[0,0,1]],
                   triangles=[[1,2,3],[0,3,2],[0,1,3],[0,2,1]])
BLOCK = dict(center=[0,0,0], size_m=[2,2,2], discretization=[2,1,1])
VARIOGRAM = dict(model="spherical", nugget=0.1, partial_sill=0.9, ranges_m=[10,10,10])
NEIGHBORHOOD = dict(radius=12, min_samples=1, max_samples=5, max_per_hole=1)
GSLIB_SEARCH = dict(min_samples=1, max_samples=8, radii_m=[20,15,10], angles_deg=[0,0,0])
GSLIB_GRID = dict(counts=[8,4,3], first_center=[0.5,0.5,0.5], cell_size_m=[1,1,1])
STRUCTURE = dict(model="spherical", ranges_m=[20,15,10], angles_deg=[30,0,0])
GSLIB_MODEL = dict(nugget=0.1, structures=[dict(**STRUCTURE, partial_sill=0.9)])
NSCORE_ARGS = dict(data_file="composites.dat", output_file="normal.dat", transform_file="normal.trn",
                   value_column=4, weight_column=5, trim=[-10,100])
IK_ARGS = dict(data_file="composites.dat", output_file="indicator.out", debug_file="indicator.dbg",
               columns=[1,2,3,4], trim=[-10,100], grid=GSLIB_GRID, search=GSLIB_SEARCH,
               thresholds=[1,2], global_cdf=[0.25,0.75], variograms=[GSLIB_MODEL,GSLIB_MODEL])
COK_ARGS = dict(data_file="paired.dat", output_file="cok.out", debug_file="cok.dbg",
                columns=[1,2,3,4,5], trim=[-10,100], grid=GSLIB_GRID, search=GSLIB_SEARCH, discretization=[2,2,1],
                secondary_max_samples=4, secondary_radii_m=[15,10,8], means=[2,3], nugget_matrix=[[0.1,0.0],[0.0,0.1]],
                structures=[dict(**STRUCTURE, sill_matrix=[[0.9,0.3],[0.3,1.2]])])
SGS_ARGS = dict(data_file="composites.dat", output_file="sim.out", debug_file="sim.dbg",
                columns=[1,2,3,4,5], trim=[-10,100], grid=GSLIB_GRID, search=GSLIB_SEARCH, seed=69069,
                realizations=3, max_simulated_neighbors=12, value_limits=[0,20],
                variogram=GSLIB_MODEL, transform_file="sim.trn")
SIS_ARGS = dict({key: value for key, value in SGS_ARGS.items() if key not in {"transform_file","variogram"}},
                columns=[1,2,3,4], search=dict(GSLIB_SEARCH,min_samples=0),
                indicator={key: IK_ARGS[key] for key in ("thresholds","global_cdf","variograms")})
ATLAS_ARGS = dict(
    corridor_bounds=[0,0,25,15], azimuth_deg=0, spacing_m=10, scale=500, template_id="mine-a3",
    spatial_reference=dict(horizontal_crs_epsg="EPSG:32650", horizontal_crs_wkt2=None, vertical_datum="AHD",
                           axis_order="E_N_Z_UP", handedness="right_handed", xy_unit="metre", z_unit="metre",
                           coord_epoch=None, dip_convention="negative_down", dxf_insunits=6,
                           coordinates_scaled_on_export=False,
                           local_grid_transform=dict(status="NONE", parameters_ref=None, evidence_sha256=None)),
    output_dir="runs/atlas",
)
SURVEY_DATUM = dict(horizontal_datum="EPSG:32650", vertical_datum="AHD")
SURVEY_STATIONS = [dict(station_id="A", fixed=True, xyz=[100,200,30]), dict(station_id="B", fixed=False)]
SURVEY_OBSERVATIONS = [dict(observation_id=f"obs-{i}", from_station="A", to_station="B",
                            dx=delta, dy=3, dz=4, sigma_m=[0.1,0.1,0.1]) for i, delta in enumerate([2,2.2])]
NSR_TERMS = dict(
    Cu=dict(price_per_payable_unit=100, recovery=0.8, payable_fraction=0.9, metal_unit="kg",
            grade_to_metal_units_per_tonne=0.01, smelter_deduction_per_recovered_unit=2),
    Au=dict(price_per_payable_unit=50, recovery=0.5, payable_fraction=1, metal_unit="g",
            grade_to_metal_units_per_tonne=1, smelter_deduction_per_recovered_unit=10),
)
NSR_BLOCKS = [
    dict(block_id="a", grades={"Cu": 2, "Au": 1}, volume_m3=1, density_t_per_m3=2, bounds=[0,0,0,1,1,1]),
    dict(block_id="b", grades={"Cu": 1, "Au": 0}, volume_m3=1, density_t_per_m3=None, bounds=[1,0,0,2,1,1]),
]
STOPE_BLOCKS = [
    dict(block_id="ore-1", bounds=[0,0,0,1,1,1], nsr_per_t=20, density_t_per_m3=2),
    dict(block_id="waste", bounds=[1,0,0,2,1,1], nsr_per_t=2, density_t_per_m3=3),
    dict(block_id="ore-2", bounds=[2,0,0,3,1,1], nsr_per_t=20, density_t_per_m3=2),
]
STOPES = [
    dict(stope_id="s1", target_block_ids=["ore-1"], **cube([0.5,0,0,1.5,1,1])),
    dict(stope_id="s2", target_block_ids=["ore-2"], **cube([2,0,0,3,1,1])),
]
DUMP_ARGS = dict(base_polygon=[[0,0],[10,0],[10,10],[0,10]], target_volume_m3=96.5,
                 lift_height_m=1, slope_deg=45, berm_width_m=1, volume_tolerance_m3=1e-8)
PIT_ARGS = dict(
    wall_sections=[
        dict(section_id="n", toe=[0,1,10], crest=[0,3,12], berm_edge=[0,5,12]),
        dict(section_id="e", toe=[1,0,10], crest=[3,0,12], berm_edge=[5,0,12]),
    ],
    geotechnical_sectors=[
        dict(sector_id="north", from_azimuth_deg=315, to_azimuth_deg=45, max_slope_deg=45,
             min_berm_width_m=2, max_bench_height_m=2),
        dict(sector_id="rest", from_azimuth_deg=45, to_azimuth_deg=315, max_slope_deg=60,
             min_berm_width_m=1, max_bench_height_m=2),
    ],
    roads=[dict(road_id="haul", centerline=[[0,0,0],[3,4,0.5],[6,8,1]])],
    pit_rim=[[0,0,20],[2,0,20],[2,1,20],[0,1,20]],
    surface_dtm=dict(vertices=[[0,0,20],[2,0,20],[2,1,20],[0,1,20]], triangles=[[0,1,2],[0,2,3]]),
    pit_origin=[0,0,0], max_grade_pct=10, min_turn_radius_m=3,
)
NETWORK_ARGS = dict(
    nodes=[dict(node_id=key, xyz=point) for key, point in [
        ("a",[0,0,0]), ("b",[10,0,1]), ("c",[10,10,1]), ("d",[10,10,11]),
    ]],
    segments=[dict(segment_id=key, from_node=start, to_node=end, kind=kind, width_m=5, height_m=4)
              for key, start, end, kind in [("r","a","b","ramp"),("l","b","c","level"),("o","c","d","orepass")]],
    criteria={kind: dict(max_grade_pct=grade, min_turn_radius_m=None, min_width_m=4, min_height_m=4)
              for kind, grade in [("ramp",10),("level",2),("orepass",None)]},
    required_turns=[dict(node_id="b", segments=["r","l"], min_turn_radius_m=7)],
)


def signed_blast_fixture(**updates):
    digest = "a"*64
    source = dict(source_ref="survey-record", source_sha256=digest)
    payload = dict(
        package_id="synthetic-approval-audit", approval_status="APPROVED",
        engineer=dict(name="Test Record", license_id="fixture-1", licensing_authority="Fixture Registry",
                      signed_at="2026-11-26T09:00:00Z"),
        source_holes=[dict(hole_id="H1", **source)],
        bmm=[dict(monitor_id="M1", before_survey_id="survey-old", after_survey_id="survey-new",
                  before_xyz=[0,0,0], after_xyz=[1,0,0], displacement_m=[1,0,0], **source)],
        survey_deviations=[dict(hole_id="H1", survey_id="survey-new", deviation_m=[0,0.1,0], **source)],
    )
    payload.update(updates)
    private = Ed25519PrivateKey.generate()
    public = {"fixture": b64encode(private.public_key().public_bytes_raw()).decode("ascii")}
    signature = dict(key_id="fixture", signature_b64=b64encode(private.sign(packed(payload))).decode("ascii"))
    return dict(payload=payload, signature=signature), public


class AdvancedGeostatistics(unittest.TestCase):
    def test_declustering_cells_offsets_and_exact_unit_mass(self):
        samples = [sample("a", .1, 10), sample("b", .2, 20), sample("c", 10.1, 4)]
        result = cell_declustering(samples, [0.02, [1,2,3], 20], origin=[0,0,0])
        self.assertEqual(result["optimal_cell_size_m"], [1,2,3])
        self.assertAlmostEqual(result["naive_mean"], 34/3)
        self.assertAlmostEqual(result["declustered_mean"], 9.5)
        self.assertEqual(result["weights"], {"a": .25, "b": .25, "c": .5})
        self.assertEqual(sum(result["weights"].values()), 1.0)
        self.assertEqual(result["scan"][1]["occupied_cells"], [2]*8)
        shifted = cell_declustering(samples, [20], origin=[0,0,0], offsets=[[0,0,0],[.5,0,0]])
        self.assertEqual(shifted["scan"][0]["occupied_cells"], [1,2])
        self.assertNotEqual(shifted["provenance"]["input_sha256"], result["provenance"]["input_sha256"])
        with self.assertRaises(ValueError):
            cell_declustering(samples, [1], offsets=[[1,0,0]])

    def test_qkna_discrete_block_is_exact_linear_combination(self):
        samples = [sample("left", -.5, 2, hole_id="H1"), sample("right", .5, 4, hole_id="H2")]
        result = compute_qkna(samples, BLOCK, VARIOGRAM, [
            dict(NEIGHBORHOOD, candidate_id="both"), dict(NEIGHBORHOOD, candidate_id="none", radius=.3),
        ])
        qualified, absent = result["candidates"]
        c1 = .9*(1 - 1.5*.1 + .5*.1**3)
        self.assertAlmostEqual(result["sigma_b2"], (1+c1)/2, places=13)
        self.assertEqual(result["block_discretization_points"], 2)
        np.testing.assert_allclose(qualified["weights"], [.5,.5])
        np.testing.assert_allclose(qualified["sample_block_covariance"], [(1+c1)/2]*2)
        self.assertAlmostEqual(qualified["sigma_ok2"], 0, places=13)
        self.assertAlmostEqual(qualified["kriging_efficiency"], 1)
        self.assertAlmostEqual(qualified["estimate"], 3)
        self.assertAlmostEqual(qualified["regression_slope_cov_over_var"], 1.0)
        self.assertEqual(absent["status"], "INSUFFICIENT_SAMPLES")
        self.assertEqual(result["ranking"], ["both"])

    def test_signed_negative_mu_with_finite_composite_support(self):
        samples = [sample("support", 0, 5, hole_id="H1", support=dict(vector_m=[4,0,0], points=2))]
        model = dict(VARIOGRAM, model="gaussian", partial_sill=1, nugget=0)
        row = compute_qkna(samples, dict(BLOCK, discretization=[1,1,1]), model,
                           [dict(NEIGHBORHOOD, candidate_id="one")])["candidates"][0]
        covariance = exp(-0.03)
        variance = (1+exp(-0.12))/2
        self.assertLess(row["mu"], 0)
        self.assertAlmostEqual(row["mu"], variance-covariance, places=13)
        self.assertAlmostEqual(row["regression_slope"], covariance/variance, places=13)
        self.assertAlmostEqual(row["regression_slope_cov_over_var"], covariance/variance, places=13)
        self.assertAlmostEqual(row["sigma_ok2"], 1+variance-2*covariance, places=13)
        self.assertAlmostEqual(row["mean_weight"], 1-covariance/variance, places=13)

    def test_rotated_nested_qkna_with_hole_quotas_and_3d_lag_sum(self):
        block = dict(center=[0,0,0], size_m=[2,4,6], discretization=[2,2,3])
        ranges = [(4,2,1), (10,6,3)]
        sills = [0.3, 0.6]
        model = dict(model="nested_spherical", nugget=.1, structures=[
            dict(partial_sill=sill, ranges_m=radius, rotation_deg=[90,0,0])
            for sill, radius in zip(sills, ranges)
        ])
        points = list(product([-.5,.5], [-1,1], [-2,0,2]))

        def covariance(a, b):
            x, y, z = np.asarray(a)-b
            return (.1 if x == y == z == 0 else 0) + sum(
                sill*(1-h)**2*(1+.5*h) for sill, (major, semi, minor) in zip(sills, ranges)
                if (h := ((x/major)**2+(y/semi)**2+(z/minor)**2)**.5) < 1
            )

        expected = sum(covariance(a,b) for a,b in product(points, repeat=2))/len(points)**2
        samples = [sample("keep", 1, 2, hole_id="H1"), sample("discard", 2, 3, hole_id="H1"),
                   dict(sample("out-of-ellipse", 0, 6, hole_id="H3"), xyz=[0,2,0]),
                   sample("other", -3, 5, hole_id="H2")]
        search = dict(NEIGHBORHOOD, candidate_id="ellipsoid", rotation_deg=[90,0,0], radius=[4,1,1])
        result = compute_qkna(samples, block, model, [search])
        row = result["candidates"][0]
        self.assertEqual(row["sample_ids"], ["keep","other"])
        self.assertAlmostEqual(result["sigma_b2"], expected, places=12)
        for index, sample_id in enumerate(row["sample_ids"]):
            point = next(s["xyz"] for s in samples if s["sample_id"] == sample_id)
            expected_cross = sum(covariance(point, grid) for grid in points)/len(points)
            self.assertAlmostEqual(row["sample_block_covariance"][index], expected_cross, places=12)

    def test_exponential_and_singular_search_dispositions(self):
        model = dict(VARIOGRAM, model="exponential")
        search = dict(NEIGHBORHOOD, candidate_id="x")
        rows = [sample("x", 1, 1, hole_id="H1")]
        candidate = compute_qkna(rows, dict(BLOCK, discretization=[1,1,1]), model, [search])["candidates"][0]
        self.assertAlmostEqual(candidate["sample_block_covariance"][0], .9*exp(-.3))
        self.assertGreater(candidate["mu"], 0)
        rows.append(sample("duplicate", 1, 2, hole_id="H2"))
        singular = compute_qkna(rows, BLOCK, model, [search])["candidates"][0]
        self.assertEqual(singular["status"], "SINGULAR_COVARIANCE")

    def test_soft_boundary_only_borrows_from_mapped_contact(self):
        samples = [sample("a", -.8, 2, hole_id="A", domain="west"),
                   sample("b", .2, 8, hole_id="B", domain="east"),
                   sample("b_far", 1.2, 30, hole_id="D", domain="east"),
                   sample("other_domain", .01, 80, hole_id="C", domain="third")]
        blocks = [dict(BLOCK, block_id="near", center=[-.1,0,0], domain="west"),
                  dict(BLOCK, block_id="far", center=[-1.5,0,0], domain="west")]
        contacts = [dict(domains=["west","east"], triangles=[[[0,-2,-2],[0,2,-2],[0,0,2]]])]
        hard = estimate_multi_domain(samples, blocks, VARIOGRAM, NEIGHBORHOOD)
        soft = estimate_multi_domain(samples, blocks, VARIOGRAM, NEIGHBORHOOD,
                                     boundary_mode="soft", soft_boundary_m=1, contacts=contacts)
        self.assertTrue(all(row["ok"] == 2 for row in hard["blocks"]))
        near, far = soft["blocks"]
        self.assertEqual(near["sample_ids"], ["b","a"])
        self.assertEqual(near["cross_boundary_fraction"], .5)
        self.assertEqual(near["nn"], 8)
        self.assertEqual(far["cross_boundary_fraction"], 0)
        self.assertEqual(far["ok"], 2)
        with self.assertRaises(ValueError):
            estimate_multi_domain(samples, blocks, VARIOGRAM, NEIGHBORHOOD, boundary_mode="soft", soft_boundary_m=1)

    def test_swath_volume_weighting_and_denominators_on_three_axes(self):
        blocks = [dict(block_id="a", xyz=[0,0,0], volume_m3=1, ok=10, idw=10, nn=10),
                  dict(block_id="b", xyz=[.1,.1,.1], volume_m3=3, ok=14, idw=None, nn=2),
                  dict(block_id="c", xyz=[2,2,2], volume_m3=1, ok=None, idw=1, nn=0)]
        observations = [sample("r", 0, 10), dict(sample("zero", 2, 0), xyz=[2,2,2])]
        swaths = swath_validation_4curve(blocks, observations, 1)
        for axis in "xyz":
            first, second = swaths["axes"][axis]
            self.assertEqual(first["curves"], dict(ok=13, idw=10, nn=4, composites=10))
            self.assertEqual(first["estimated_block_counts"]["idw"], 1)
            self.assertEqual(first["block_count"], 2)
            self.assertEqual(first["composite_count"], 1)
            self.assertEqual(first["flagged_methods"], ["ok","nn"])
            self.assertEqual(second["flagged_methods"], ["idw"])
            self.assertIsNone(second["difference_from_composites_pct"]["idw"])


class GslibAndResources(unittest.TestCase):
    def test_native_parameter_record_dialects_and_seeds(self):
        nscore = build_gslib_nscore_spec(**NSCORE_ARGS)
        ik = build_gslib_ik3d_spec(**IK_ARGS)
        cok = build_gslib_cokb3d_spec(**COK_ARGS)
        sgs = build_gslib_sgsim_spec(**SGS_ARGS)
        sis = build_gslib_sgsim_spec(**SIS_ARGS, program="SISIM")
        for result, program, size in ((nscore,"NSCORE",8),(ik,"IK3D",30),(cok,"COKB3D",32),
                                      (sgs,"SGSIM",32),(sis,"SISIM",41)):
            with self.subTest(program=program):
                lines = result["parameter_text"].splitlines()
                self.assertEqual(lines[0], f"Parameters for {program}")
                self.assertEqual(lines[2], "START OF PARAMETERS:")
                self.assertEqual(len(lines[3:]), size)
                self.assertEqual(sha256(result["parameter_text"].encode("ascii")).hexdigest(), result["parameter_sha256"])
                self.assertEqual(result["native_execution_status"], "PLANNED")
                if program in {"SGSIM", "SISIM"}:
                    self.assertIn("69069", lines)
        self.assertEqual(nscore["parameter_text"].splitlines()[3:6], ["composites.dat", "4 5", "-10.0 100.0"])
        self.assertIn("1 2\n1 0.0\n1 0.3 30.0 0.0 0.0", cok["parameter_text"])
        with self.assertRaises(ValueError):
            build_gslib_nscore_spec(**dict(NSCORE_ARGS, output_file="../source.dat"))
        with self.assertRaises(ValueError):
            build_gslib_sgsim_spec(**dict(SGS_ARGS, seed=2))

    def test_normal_score_tied_and_inverse_quantiles(self):
        result = normal_score_transform_verify([1,1,4,9], weights=[1,1,2,2])
        self.assertTrue(result["monotonic"])
        self.assertEqual(result["inverse_values"], [1,1,4,9])
        np.testing.assert_allclose([row["probability"] for row in result["transform_table"]], [1/6,.5,5/6])
        self.assertLess(result["max_quantile_error"], 1e-14)
        good = normal_score_transform_verify([1,1,4,9], weights=[1,1,2,2], native_scores=result["scores"])
        self.assertTrue(good["native_check"]["pass_check"])
        bad = normal_score_transform_verify([1,1,4,9], weights=[1,1,2,2], native_scores=[0,0,0,0])
        self.assertFalse(bad["native_check"]["pass_check"])

    def test_indicator_order_and_bounded_isotonic_correction(self):
        result = verify_indicator_order_relations([1,2,3,4], [[-.2,.7,.3,1.2],[.1,.4,.4,.9]])
        self.assertEqual(result["order_violation_count"], 1)
        self.assertEqual(result["bounds_violation_count"], 2)
        self.assertEqual(result["rows_corrected"], 1)
        self.assertEqual(result["rows"][0]["corrected_cdf"], [0,.5,.5,1])
        self.assertEqual(result["rows"][1]["corrected_cdf"], [.1,.4,.4,.9])

    def test_lmc_psd_singular_valid_and_indefinite_rejected(self):
        result = verify_lmc_positive_definite([[[1,1],[1,1]],[[1,2],[2,1]],[[1,1],[2,1]]])
        first, second, third = result["matrices"]
        self.assertTrue(first["positive_semidefinite"])
        self.assertFalse(first["positive_definite"])
        self.assertEqual(second["eigenvalues"], [-1,3])
        self.assertFalse(third["symmetric"])
        self.assertFalse(result["valid"])
        with self.assertRaises(ValueError):
            build_gslib_cokb3d_spec(**dict(COK_ARGS, nugget_matrix=[[1,2],[2,1]]))

    def test_conditional_replay_and_cell_coverage(self):
        values = [[1,None],[3,None],[5,4]]
        result = summarize_conditional_simulations(values, seed=69069, program="SGSIM",
                                                   repeated_realizations=values)
        row, sparse = result["cells"]
        self.assertTrue(result["same_seed_replay_matches"])
        self.assertEqual(row["e_type"], 3)
        np.testing.assert_allclose([row["p10"],row["p50"],row["p90"]], [1.4,3,4.6])
        self.assertEqual(sparse["realization_count"], 1)
        self.assertEqual(sparse["realization_denominator"], 3)
        tampered = summarize_conditional_simulations(values, seed=69069, program="SISIM",
                                                     repeated_realizations=[[1,None],[3,None],[8,4]])
        self.assertFalse(tampered["same_seed_replay_matches"])

    def test_nsr_terms_and_missing_density_are_explicit(self):
        result = compute_block_nsr(NSR_BLOCKS, NSR_TERMS, currency="USD")
        first, second = result["blocks"]
        self.assertAlmostEqual(first["nsr_per_t"], 21.408)
        self.assertAlmostEqual(first["total_value"], 42.816)
        self.assertAlmostEqual(first["elements"]["Cu"]["contained_metal"], .04)
        self.assertIsNotNone(second["nsr_per_t"])
        self.assertIsNone(second["tonnes"])
        self.assertIsNone(second["total_value"])
        self.assertIsNone(second["elements"]["Cu"]["payable_metal"])
        self.assertIsNone(result["tonnes"])
        self.assertIsNone(result["total_value"])
        self.assertEqual(result["density_coverage"]["blocks_total"], 2)
        self.assertEqual(result["density_coverage"]["volume_fraction"], .5)
        terms = deepcopy(NSR_TERMS)
        del terms["Cu"]["smelter_deduction_per_recovered_unit"]
        with self.assertRaises(KeyError):
            compute_block_nsr(NSR_BLOCKS, terms, currency="USD")

    def test_audit_bundle_seals_content_dag_standards_and_cp(self):
        qkna = compute_qkna([sample("a", 0, 3, hole_id="H")], BLOCK, VARIOGRAM,
                            [dict(NEIGHBORHOOD, candidate_id="test")])
        swath = swath_validation_4curve([], [sample("r", 0, 10)], 10)
        fields = dict(original_reference="run/observed", recorded_by="test", recorded_at="2026-11-26T08:00:00Z")
        evidence = [dict(evidence_id="observations", role="source_data", content=[1,2,3], **fields),
                    dict(evidence_id="model", role="qkna", depends_on=["observations"], content=qkna, **fields),
                    dict(evidence_id="trend", role="swath", depends_on=["model"], content=swath, **fields)]
        templates = ["JORC_2012","JORC_2026_DRAFT","GBT_17766_2020"]
        result = build_resource_audit_bundle(evidence, standards=templates, project_id="矿山")
        document, seal = result["json"], result["sealed_manifest"]
        self.assertEqual(document["certification_status"], "UNAPPROVED_TECHNICAL_EVIDENCE_BUNDLE")
        self.assertIsNone(document["competent_person_signoff"]["signature"])
        self.assertEqual(document["lineage"]["order"], ["observations","model","trend"])
        self.assertEqual(document["templates"][1]["status"], "DRAFT_REVIEW_REFERENCE")
        self.assertEqual(document["qkna_summaries"][0]["ranking"], ["test"])
        self.assertEqual(document["swath_summaries"][0]["axes"]["x"]["composite_count"], 1)
        self.assertIn("density_coverage", {row["role"] for row in document["missing_evidence"]})
        self.assertEqual(seal["files"]["resource-evidence.json"], sha256(packed(document)).hexdigest())
        self.assertEqual(seal["files"]["resource-evidence.md"], sha256(result["markdown"].encode("utf-8")).hexdigest())
        self.assertEqual(result["manifest_sha256"], sha256(packed(seal)).hexdigest())
        evidence[0]["depends_on"] = ["trend"]
        with self.assertRaisesRegex(ValueError, "Cycle"):
            build_resource_audit_bundle(evidence, standards=templates, project_id="mine")


class MineEngineering(unittest.TestCase):
    def test_pit_sector_wrap_grade_equality_and_rim(self):
        result = verify_pit_design(**PIT_ARGS)
        self.assertTrue(result["pass_check"])
        self.assertEqual([row["constraints"]["sector_id"] for row in result["wall_checks"]], ["north","rest"])
        self.assertEqual(result["wall_checks"][0]["slope_deg"], 45)
        self.assertEqual(result["road_checks"][0]["max_observed_grade_pct"], 10)
        self.assertEqual(max(row["uncovered_m"] for row in result["rim_clip_checks"]), 0)

    def test_pit_detects_interior_dtm_break_and_tight_road_turn(self):
        surface = dict(vertices=[[0,0,20],[1,0,22],[2,0,20],[0,1,20],[1,1,22],[2,1,20]],
                       triangles=[[0,1,4],[0,4,3],[1,2,5],[1,5,4]])
        roads = [dict(road_id="bend", centerline=[[0,0,0],[1,0,0],[1,1,0]])]
        result = verify_pit_design(**dict(PIT_ARGS, surface_dtm=surface, roads=roads))
        self.assertFalse(result["pass_check"])
        self.assertEqual(result["rim_clip_checks"][0]["max_z_error_m"], 2)
        self.assertAlmostEqual(result["road_checks"][0]["min_observed_turn_radius_m"], 2**-.5)
        self.assertEqual(result["road_checks"][0]["violations"][0]["check"], "turn_radius_m")

    def test_dump_square_frustum_partial_lift_and_capacity(self):
        result = solve_dump_lifts(**DUMP_ARGS)
        self.assertEqual(result["status"], "REACHED")
        self.assertEqual(result["lift_count"], 2)
        first, second = result["lifts"]
        self.assertAlmostEqual(first["volume_m3"], 100-20+4/3, places=9)
        self.assertAlmostEqual(first["next_base_area_m2"], 36, places=9)
        self.assertAlmostEqual(second["height_m"], .5, places=9)
        self.assertAlmostEqual(second["volume_m3"], 18-3+1/6, places=9)
        self.assertAlmostEqual(result["volume_error_m3"], 0, places=9)
        infeasible = solve_dump_lifts(**dict(DUMP_ARGS, target_volume_m3=1000))
        self.assertEqual(infeasible["status"], "CAPACITY_SHORTFALL")
        self.assertTrue(infeasible["capacity_limited"])

    def test_underground_graph_turns_clearance_and_vertical_orepass(self):
        result = verify_underground_network(**NETWORK_ARGS)
        self.assertTrue(result["pass_check"])
        self.assertEqual(result["components"], [["a","b","c","d"]])
        self.assertIsNone(result["segment_checks"][2]["max_observed_grade_pct"])
        self.assertAlmostEqual(result["turn_checks"][0]["radius_m"], 50**.5)
        bad = deepcopy(NETWORK_ARGS)
        bad["nodes"].append(dict(node_id="isolated", xyz=[20,30,40]))
        bad["segments"][0]["width_m"] = 3.9
        bad["required_turns"][0]["min_turn_radius_m"] = 8
        checked = verify_underground_network(**bad)
        self.assertFalse(checked["connected"])
        self.assertFalse(checked["pass_check"])
        self.assertFalse(checked["turn_checks"][0]["pass_check"])
        self.assertEqual(checked["segment_checks"][0]["violations"][0]["check"], "clearance_width_m")

    def test_stope_true_overlap_mass_dilution_recovery_and_pillar(self):
        result = evaluate_nsr_stopes(STOPE_BLOCKS, STOPES, nsr_cutoff_per_t=10, required_pillar_m=.6)
        first, second = result["stopes"]
        self.assertEqual(first["source_block_ids"], ["ore-1","waste"])
        self.assertAlmostEqual(first["modeled_volume_m3"], 1)
        self.assertAlmostEqual(first["dilution_pct"], 60)
        self.assertAlmostEqual(first["dilution_volume_pct"], 50)
        self.assertAlmostEqual(first["recovery_pct"], 50)
        self.assertAlmostEqual(first["mined_tonnes"], 2.5)
        self.assertAlmostEqual(second["recovery_pct"], 100)
        self.assertAlmostEqual(result["min_pillar_m"], .5)
        self.assertFalse(result["pillars"][0]["pass_check"])

    def test_stope_clips_tetrahedral_volume_and_preserves_missing_density(self):
        blocks = [dict(block_id="left", bounds=[0,0,0,.5,1,1], nsr_per_t=20, density_t_per_m3=None),
                  dict(block_id="right", bounds=[.5,0,0,1,1,1], nsr_per_t=2, density_t_per_m3=2)]
        stope = dict(stope_id="oblique", target_block_ids=["left"], **TETRAHEDRON)
        row = evaluate_nsr_stopes(blocks, [stope], nsr_cutoff_per_t=10)["stopes"][0]
        self.assertAlmostEqual(row["overlaps"][1]["overlap_volume_m3"], 1/48, places=13)
        self.assertAlmostEqual(row["modeled_volume_m3"], 1/6, places=13)
        self.assertTrue(row["block_coverage_complete"])
        self.assertAlmostEqual(row["dilution_volume_pct"], 12.5)
        for field in ("dilution_pct","recovery_pct","mined_tonnes","total_value","target_ore_tonnes"):
            self.assertIsNone(row[field], field)
        self.assertEqual(row["density_coverage"]["overlapping_blocks_total"], 2)
        self.assertEqual(row["density_coverage"]["overlapping_blocks_with_density"], 1)

    def test_stope_void_is_subtracted_from_both_blocks(self):
        outer = cube([0,0,0,2,2,2])
        inner = cube([.5,.5,.5,1.5,1.5,1.5])
        hollow = dict(stope_id="hollow", target_block_ids=["first"], vertices=outer["vertices"]+inner["vertices"],
                      triangles=outer["triangles"]+[[index+8 for index in f[::-1]] for f in inner["triangles"]])
        rows = [dict(block_id="first", bounds=[0,0,0,1,2,2], nsr_per_t=20, density_t_per_m3=2),
                dict(block_id="second", bounds=[1,0,0,2,2,2], nsr_per_t=4, density_t_per_m3=2)]
        stope = evaluate_nsr_stopes(rows, [hollow], nsr_cutoff_per_t=10)["stopes"][0]
        self.assertAlmostEqual(stope["solid_volume_m3"], 7)
        self.assertTrue(stope["block_coverage_complete"])
        np.testing.assert_allclose([row["overlap_volume_m3"] for row in stope["overlaps"]], [3.5,3.5])
        self.assertAlmostEqual(stope["recovery_pct"], 87.5)

    def test_blast_signed_metadata_and_read_only_tamper_detection(self):
        approved, keys = signed_blast_fixture()
        clean = audit_approved_blast_package(approved, keys)
        self.assertTrue(clean["signature_valid"])
        self.assertTrue(clean["evidence_complete"])
        self.assertEqual(clean["source_hole_count"], 1)
        self.assertNotIn("payload",clean)
        approved["payload"]["bmm"][0]["displacement_m"][0] = 2
        tampered = audit_approved_blast_package(approved, keys)
        self.assertFalse(tampered["signature_valid"])
        self.assertIn("bmm_displacement_residual", {row["check"] for row in tampered["defects"]})
        incomplete, keys = signed_blast_fixture(survey_deviations=[])
        result = audit_approved_blast_package(incomplete, keys)
        self.assertTrue(result["signature_valid"])
        self.assertFalse(result["evidence_complete"])


class TopologySurveyAndPlotting(unittest.TestCase):
    def test_two_closed_manifolds_touch_at_pinch_vertex(self):
        vertices = TETRAHEDRON["vertices"] + [[-1,0,0],[0,-1,0],[0,0,-1]]
        triangles = TETRAHEDRON["triangles"] + [[a+3 if a else 0 for a in reversed(f)] for f in TETRAHEDRON["triangles"]]
        result = inspect_solid_topology(vertices, triangles)
        self.assertFalse(result["valid"])
        self.assertTrue(result["closed"])
        self.assertEqual(result["shell_count"], 2)
        self.assertEqual(result["non_manifold_edges"], [])
        self.assertEqual(result["non_manifold_vertices"], [0])
        self.assertEqual([row["genus"] for row in result["shells"]], [0,0])

    def test_nonadjacent_skew_and_coplanar_triangles_intersect(self):
        vertices = [[0,0,0],[2,0,0],[0,2,0], [.5,.25,-1],[.5,.25,1],[.5,1.5,0],
                    [1,0,0],[2,1,0],[0,1,0], [1.5,1.5,-1],[1.5,1.5,1],[2,2,0]]
        result = inspect_solid_topology(vertices, [[0,1,2],[3,4,5],[6,7,8],[9,10,11]])
        self.assertIn([0,1], result["self_intersecting_face_pairs"])
        self.assertIn([0,2], result["self_intersecting_face_pairs"])
        self.assertNotIn([0,3], result["self_intersecting_face_pairs"])
        self.assertFalse(result["closed"])

    def test_torus_genus_one_and_cavity_orientation(self):
        nx, ny = (12, 8)
        vertices = [[(3+cos(v))*cos(u), (3+cos(v))*sin(u), sin(v)]
                    for u, v in product((2*pi*i/nx for i in range(nx)), (2*pi*j/ny for j in range(ny)))]
        triangles = []
        for i, j in product(range(nx), range(ny)):
            a,b,c,d = (i*ny+j, ((i+1)%nx)*ny+j, ((i+1)%nx)*ny+(j+1)%ny, i*ny+(j+1)%ny)
            triangles.extend([[a,b,c],[a,c,d]])
        torus = inspect_solid_topology(vertices, triangles)
        self.assertTrue(torus["valid"])
        self.assertEqual(torus["shells"][0]["euler_characteristic"], 0)
        self.assertEqual(torus["shells"][0]["genus"], 1)
        outer, inner = cube([-2,-2,-2,2,2,2]), cube([-1,-1,-1,1,1,1])
        cavity = inspect_solid_topology(outer["vertices"]+inner["vertices"],
                                       outer["triangles"]+[[index+8 for index in reversed(f)] for f in inner["triangles"]])
        self.assertTrue(cavity["valid"])
        self.assertEqual([row["nesting_depth"] for row in cavity["shells"]], [0,1])
        self.assertAlmostEqual(cavity["signed_volume_m3"], 56)
        inverted = inspect_solid_topology(outer["vertices"], [list(reversed(f)) for f in outer["triangles"]])
        self.assertFalse(inverted["valid"])
        self.assertAlmostEqual(inverted["signed_volume_m3"], -64)

    def test_open_fan_good_and_bad_faces_detected(self):
        open_mesh = inspect_solid_topology(**dict(TETRAHEDRON, triangles=TETRAHEDRON["triangles"][:3]))
        self.assertTrue(open_mesh["manifold"])
        self.assertFalse(open_mesh["closed"])
        bad = inspect_solid_topology(**dict(TETRAHEDRON, triangles=[*TETRAHEDRON["triangles"],
                                                                     [0,0,1], [1,2,3]]))
        self.assertEqual(bad["degenerate_faces"], [4])
        self.assertEqual(bad["duplicate_face_pairs"], [[0,5]])

    def test_survey_fixed_station_covariance_and_statistical_disposition(self):
        result = adjust_survey_network_3d(SURVEY_STATIONS, SURVEY_OBSERVATIONS, **SURVEY_DATUM)
        self.assertTrue(result["geometric_writeback_ready"])
        self.assertTrue(result["statistical_pass"])
        np.testing.assert_allclose(result["stations"]["B"]["xyz"], [102.1,203,34])
        np.testing.assert_allclose(result["prior_coordinate_covariance_m2"], np.eye(3)*.005)
        np.testing.assert_allclose(result["posterior_coordinate_covariance_m2"], np.eye(3)/300)
        self.assertAlmostEqual(result["chi_square"]["statistic"], 2)
        self.assertEqual(result["degrees_of_freedom"], 3)
        for row in result["observations"]:
            np.testing.assert_allclose(row["redundancy_number"], [.5,.5,.5])
        anomalous = deepcopy(SURVEY_OBSERVATIONS)
        anomalous[1]["dx"] = 20
        bad = adjust_survey_network_3d(SURVEY_STATIONS, anomalous, **SURVEY_DATUM)
        self.assertTrue(bad["geometric_writeback_ready"])
        self.assertFalse(bad["statistical_pass"])

    def test_survey_rank_deficiency_and_no_redundancy(self):
        free = [dict(row, fixed=False) for row in SURVEY_STATIONS]
        result = adjust_survey_network_3d(free, SURVEY_OBSERVATIONS, **SURVEY_DATUM)
        self.assertEqual(result["rank_deficiency"], 3)
        self.assertTrue(result["statistical_pass"])
        self.assertFalse(result["geometric_writeback_ready"])
        self.assertIsNone(result["stations"]["B"]["xyz"])
        self.assertIsNone(result["prior_coordinate_covariance_m2"])
        single = adjust_survey_network_3d(SURVEY_STATIONS, SURVEY_OBSERVATIONS[:1], **SURVEY_DATUM)
        self.assertTrue(single["geometric_writeback_ready"])
        self.assertIsNone(single["statistical_pass"])

    def test_survey_full_prior_covariance_and_invalid_weight_models(self):
        rows = [dict(row) for row in SURVEY_OBSERVATIONS]
        for row in rows:
            del row["sigma_m"]
            row["covariance_m2"] = [[.01,.002,0],[.002,.01,0],[0,0,.01]]
        result = adjust_survey_network_3d(SURVEY_STATIONS, rows, **SURVEY_DATUM)
        np.testing.assert_allclose(result["prior_coordinate_covariance_m2"], np.array(rows[0]["covariance_m2"])/2)
        rows[1]["covariance_m2"][0][1] = .1
        with self.assertRaisesRegex(ValueError, "symmetric"):
            adjust_survey_network_3d(SURVEY_STATIONS, rows, **SURVEY_DATUM)

    def test_atlas_sheet_geometry_scale_and_paths(self):
        plan = plan_batch_section_atlas(**ATLAS_ARGS)
        self.assertEqual(plan["section_count"], 3)
        np.testing.assert_allclose([row["station_m"] for row in plan["sections"]], [2.5,12.5,22.5])
        self.assertEqual(plan["sections"][0]["from_xy"], [2.5,0])
        self.assertEqual(plan["sections"][0]["to_xy"], [2.5,15])
        self.assertEqual(plan["sections"][0]["plotted_width_mm"], 30)
        self.assertEqual(plan["template"]["north_arrow"]["reference"], "grid north")
        oblique = plan_batch_section_atlas(**dict(ATLAS_ARGS, azimuth_deg=32, spacing_m=8))
        self.assertGreater(oblique["section_count"], 3)
        self.assertTrue(all(row["section_length_m"] > 0 for row in oblique["sections"]))
        self.assertEqual(plan["handoff"]["status"], "AWAITING_EXPORTED_ARTIFACTS")
        with self.assertRaises(OperationRejected):
            plan_batch_section_atlas(**dict(ATLAS_ARGS, output_dir="../outside"))


class Phase3McpAcceptance(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory(dir=ROOT / "tests", prefix="phase3-")
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        self.native = AsyncMock(side_effect=AssertionError("Offline operation called native Surpac"))
        self.agent = AgentMCP(self.root, profile="core", backend={"surpac_scl_call": self.native})

    async def compute(self, op_id, inputs, *, server=None):
        server = server or self.agent
        return await server.call_tool("surpac_operation_run", dict(op_id=op_id, arguments=inputs,
                                                                   idempotency_key="phase3-"+op_id))

    async def test_all_versioned_operations_round_trip_and_static_profiles(self):
        samples = [sample("a",0,2, hole_id="A", domain="dom")]
        package, keys = signed_blast_fixture()
        examples = {
            "geostat.declustering@1": dict(samples=[sample("a",0,2)], cell_sizes=[1,2]),
            "geostat.qkna@1": dict(samples=[sample("a",0,2,hole_id="A")], block=BLOCK, variogram=VARIOGRAM,
                                  neighborhoods=[dict(candidate_id="one", **NEIGHBORHOOD)]),
            "geostat.multi_domain_estimate@1": dict(samples=samples, blocks=[dict(BLOCK,domain="dom",block_id="a")],
                                                   variogram=VARIOGRAM, neighborhood=NEIGHBORHOOD),
            "geostat.swath_4curve@1": dict(blocks=[], composites=[sample("a",0,2)], slice_size_m=1),
            "geostat.gslib_plan@1": dict(program="NSCORE", parameters=NSCORE_ARGS),
            "geostat.verify_normal_score@1": dict(values=[1,2,3]),
            "geostat.verify_indicator_order@1": dict(thresholds=[1,2], probabilities=[[.4,.2]]),
            "geostat.verify_lmc@1": dict(matrices=[[[1,0],[0,1]]]),
            "geostat.summarize_simulations@1": dict(realizations=[[1,2],[3,4]], program="SGSIM", seed=69069),
            "resource.compute_nsr@1": dict(blocks=NSR_BLOCKS, terms=NSR_TERMS, currency="USD"),
            "resource.audit_bundle@1": dict(evidence=[], standards=["JORC_2012"], project_id="sample"),
            "openpit.verify_design@1": PIT_ARGS,
            "openpit.solve_dump@1": DUMP_ARGS,
            "underground.verify_network@1": NETWORK_ARGS,
            "underground.evaluate_stope_nsr@1": dict(blocks=STOPE_BLOCKS, stopes=STOPES, nsr_cutoff_per_t=10),
            "blast.audit_approved@1": dict(package=package, trusted_public_keys=keys),
            "solid.inspect_topology@1": TETRAHEDRON,
            "survey.adjust_3d@1": dict(stations=SURVEY_STATIONS, observations=SURVEY_OBSERVATIONS, **SURVEY_DATUM),
            "plotting.plan_batch_atlas@1": ATLAS_ARGS,
        }
        tools = {row.name: row for row in await self.agent.list_tools()}
        result_schema = Draft202012Validator(tools["surpac_operation_run"].outputSchema)
        for op_id, params in examples.items():
            with self.subTest(op_id=op_id):
                discovery = await self.agent.call_tool("surpac_discover", {"query": op_id})
                self.assertIn(op_id, {entry["op_id"] for entry in discovery.structuredContent["operations"]})
                described = await self.agent.call_tool("surpac_describe_operation", {"op_id": op_id})
                operation = described.structuredContent["operation"]
                Draft202012Validator(operation["input_schema"]).validate(params)
                self.assertEqual(operation["side_effects"], [])
                response = await self.compute(op_id, params)
                self.assertFalse(response.isError, response.structuredContent)
                result_schema.validate(response.structuredContent)
                self.assertIsNone(response.structuredContent["operation_id"])
                self.assertIsInstance(response.structuredContent["result"], dict)
        self.native.assert_not_awaited()
        self.assertFalse((self.root/"runs").exists())
        for profile, admitted, omitted in [
            ("resource", "resource.compute_nsr@1", "openpit.verify_design@1"),
            ("mining", "blast.audit_approved@1", "survey.adjust_3d@1"),
            ("survey", "plotting.plan_batch_atlas@1", "geostat.qkna@1"),
        ]:
            server = AgentMCP(self.root, profile=profile)
            admitted_response = await self.compute(admitted, examples[admitted], server=server)
            self.assertFalse(admitted_response.isError, profile)
            hidden = await server.call_tool("surpac_discover", {"query": omitted})
            self.assertEqual(hidden.structuredContent["count"], 0, profile)
            describe = await server.call_tool("surpac_describe_operation", {"op_id": omitted})
            rejected = await self.compute(omitted, examples[omitted], server=server)
            for response in (describe, rejected):
                self.assertEqual(response.structuredContent["diagnostic"]["code"], "SURPAC_E404_OPERATION_KIND")
        print(f"PHASE3_METRIC verified_round_trip_op_ids={len(examples)}", flush=True)

    async def test_catalog_size_and_legacy_hashes(self):
        current = await self.agent.list_tools()
        old = sorted(await AgentMCP(self.root, profile="legacy").list_tools(), key=lambda row: row.name)

        def compact(document):
            return json.dumps(document, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")

        byte_count = len(compact([row.model_dump(mode="json", exclude_none=True) for row in current]))
        output_schemas = sum(row.outputSchema is not None for row in current)
        names_sha = sha256(compact([row.name for row in old])).hexdigest()
        schemas_sha = sha256(compact([[row.name, row.inputSchema] for row in old])).hexdigest()
        self.assertEqual(len(current), 20)
        self.assertLessEqual(byte_count, 22000)
        self.assertEqual(output_schemas, 20)
        self.assertEqual(len(old), 110)
        self.assertEqual(names_sha, "dda1387fcf8c0688608cb613f0b161c000b3984085042a64faad3c61e40c8f92")
        self.assertEqual(schemas_sha, "410b1b2e574f0d7b1c9b08382e972d20b51b2f02fb03b1243943b9fa894ff0bc")
        print(f"PHASE3_METRIC core={len(current)} core_bytes={byte_count} output_schemas={output_schemas} "
              f"legacy={len(old)} names_sha={names_sha} schemas_sha={schemas_sha}", flush=True)

    async def test_gslib_parameter_subcommands_are_routable(self):
        for program, params in (("IK3D",IK_ARGS),("COKB3D",COK_ARGS),("SGSIM",SGS_ARGS),("SISIM",SIS_ARGS)):
            with self.subTest(program=program):
                reply = await self.compute("geostat.gslib_plan@1", dict(program=program, parameters=params))
                self.assertFalse(reply.isError, reply.structuredContent)
                self.assertEqual(reply.structuredContent["result"]["program"], program)

    async def test_estimates_feed_the_audit_and_nsr_feeds_the_stope(self):
        training = [sample("a",-.5,2,hole_id="H1",domain="ore"), sample("b",.5,4,hole_id="H2",domain="ore")]
        composites = [{key: row[key] for key in ("sample_id","xyz","grade")} for row in training]
        qkna = await self.compute("geostat.qkna@1", dict(
            samples=[{key: val for key, val in row.items() if key != "domain"} for row in training],
            block=BLOCK, variogram=VARIOGRAM, neighborhoods=[dict(NEIGHBORHOOD,candidate_id="standard")]))
        estimated = await self.compute("geostat.multi_domain_estimate@1", dict(
            samples=training, blocks=[dict(BLOCK,domain="ore",block_id="a")],
            variogram=VARIOGRAM, neighborhood=NEIGHBORHOOD))
        self.assertFalse(estimated.isError, estimated.structuredContent)
        swath = await self.compute("geostat.swath_4curve@1", dict(
            blocks=estimated.structuredContent["result"]["blocks"], composites=composites, slice_size_m=10))
        evidence = [dict(evidence_id=key, role=key, content=reply.structuredContent["result"])
                    for key, reply in (("qkna",qkna),("swath",swath))]
        evidence[1]["depends_on"] = ["qkna"]
        audit = await self.compute("resource.audit_bundle@1", dict(evidence=evidence, standards=["JORC_2012"],
                                                                 project_id="mining"))
        self.assertFalse(audit.isError, audit.structuredContent)
        document = audit.structuredContent["result"]["json"]
        self.assertEqual(document["qkna_summaries"][0]["ranking"], ["standard"])
        self.assertEqual(document["swath_summaries"][0]["axes"]["x"]["block_count"], 1)
        nsr = await self.compute("resource.compute_nsr@1", dict(blocks=NSR_BLOCKS, terms=NSR_TERMS, currency="USD"))
        stope = dict(stope_id="s", target_block_ids=["a"], **cube([.5,0,0,1.5,1,1]))
        evaluated = await self.compute("underground.evaluate_stope_nsr@1", dict(
            blocks=nsr.structuredContent["result"]["blocks"], stopes=[stope], nsr_cutoff_per_t=10))
        self.assertFalse(evaluated.isError, evaluated.structuredContent)
        row = evaluated.structuredContent["result"]["stopes"][0]
        self.assertEqual(row["source_block_ids"], ["a","b"])
        self.assertEqual(row["density_coverage"]["overlapping_blocks_with_density"], 1)
        self.assertIsNone(row["mined_tonnes"])
        self.assertIsNone(row["dilution_pct"])

    async def test_mcp_atlas_handoff_to_consumer_receipt_and_tampered_reopen(self):
        reply = await self.compute("plotting.plan_batch_atlas@1", ATLAS_ARGS)
        self.assertFalse(reply.isError)
        plan = reply.structuredContent["result"]
        artifacts, reopened_paths, reopened_sha = {}, {}, {}
        for section in plan["sections"]:
            section_id = section["section_id"]
            artifacts[section_id] = {}
            for role, path in section["planned_files"].items():
                data = f"Offline test fixture {section_id} {role}".encode()
                produced = self.root / path
                produced.parent.mkdir(parents=True, exist_ok=True)
                produced.write_bytes(data)
                digest = sha256(data).hexdigest()
                artifacts[section_id][role] = dict(sha256=digest, bytes=len(data))
                key = f"{section_id}/{role}"
                reopened_paths[key] = path.replace("/atlas/", "/reopened/")
                reopened_sha[key] = digest
                reopened = self.root / reopened_paths[key]
                reopened.parent.mkdir(parents=True, exist_ok=True)
                reopened.write_bytes(data)
        ready = await self.compute("plotting.plan_batch_atlas@1", dict(ATLAS_ARGS,handoff_artifacts=artifacts))
        self.assertFalse(ready.isError, ready.structuredContent)
        handoff = ready.structuredContent["result"]["handoff"]
        self.assertEqual(handoff["status"], "VERIFIED_EXPORT_INPUTS")
        self.assertEqual(handoff["manifest"]["schema"], "geo-icd/v1")
        self.assertEqual(len(handoff["manifest"]["atomic_units"]), 3)
        path = "runs/atlas/handoff.json"
        published = await self.agent.call_tool("surpac_audit_deliver", dict(action="export", manifest_path=path,
                                                                            **handoff["export_fields"]))
        self.assertFalse(published.isError, published.structuredContent)
        seal = published.structuredContent["result"]["sha256"]
        self.assertEqual(json.loads((self.root/path).read_bytes()), handoff["manifest"])
        receipt = dict(schema="geo-icd-receipt/v1", manifest_sha256=seal, consumer=dict(name="Offline fixture",version="1"),
                       status="accepted", transform_applied="IDENTITY", imported_counts={"sections": 3},
                       max_position_error_m=0, dropped_or_renamed_fields=[], reopened_sha256=reopened_sha,
                       rejection_reasons=[])
        readback = dict(action="validate_receipt", manifest_path=path, manifest_sha256=seal, receipt=receipt,
                        reopened_files=reopened_paths)
        accepted = await self.agent.call_tool("surpac_audit_deliver", readback)
        self.assertFalse(accepted.isError, accepted.structuredContent)
        self.assertEqual(accepted.structuredContent["result"]["status"], "accepted")
        omitted = await self.agent.call_tool("surpac_audit_deliver",
                                             {key: val for key, val in readback.items() if key != "reopened_files"})
        self.assertTrue(omitted.isError)
        (self.root / next(iter(reopened_paths.values()))).write_bytes(b"modified reopened fixture")
        rejected = await self.agent.call_tool("surpac_audit_deliver", readback)
        self.assertTrue(rejected.isError)
        self.assertEqual(rejected.structuredContent["diagnostic"]["code"], "SURPAC_E412_ARTIFACT_SHA_MISMATCH")

    async def test_schema_and_engineering_rejections_remain_structured(self):
        schema = await self.compute("survey.adjust_3d@1", dict(stations=SURVEY_STATIONS, observations=SURVEY_OBSERVATIONS))
        self.assertEqual(schema.structuredContent["diagnostic"]["code"], "SURPAC_E422_OPERATION_ARGUMENTS")
        rejected = await self.compute("openpit.solve_dump@1", dict(DUMP_ARGS, slope_deg=90))
        self.assertEqual(rejected.structuredContent["diagnostic"]["code"], "SURPAC_E422_ENGINEERING_INPUT")
        legacy = await AgentMCP(self.root, profile="legacy").call_tool("surpac_operation_run", {
            "op_id": "geostat.declustering@1", "arguments": {}, "idempotency_key": "offline",
        })
        self.assertEqual(legacy.structuredContent["diagnostic"]["code"], "SURPAC_E404_TOOL_PROFILE")


if __name__ == "__main__":
    unittest.main()
