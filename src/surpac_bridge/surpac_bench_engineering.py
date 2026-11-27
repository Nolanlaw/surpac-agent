"""Engineering benchmark inputs and analytic oracles on synthetic supports."""

from __future__ import annotations

import csv
from functools import partial
from hashlib import sha256
from itertools import product
from math import atan2, ceil, degrees, sqrt
from statistics import NormalDist

from . import geo_icd
from .geostat_advanced import cell_declustering, compute_qkna
from .gslib_contracts import (
    build_gslib_nscore_spec, normal_score_transform_verify, verify_indicator_order_relations,
    verify_lmc_positive_definite,
)
from .mining_engineering import solve_dump_lifts, verify_pit_design, verify_underground_network
from .mining_ir import (
    SCHEMA, QUERY, STR_SCOPE, CapabilityAuthority, LocalMiningBackend, compile_ir, execute_ir,
)
from .resource_audit import compute_block_nsr
from .sidecar_blockmodel import BlockModelReader, CsvColumn, CsvLayout, ImmutableArtifact, NATIVE_CSV
from .solid_topology import inspect_solid_topology
from .stope_evaluation import evaluate_nsr_stopes
from .survey_3d_and_plotting import adjust_survey_network_3d, plan_batch_section_atlas
from .surpac_bench import Isomorph, ROLES, _case, _near, _pure


def box_mesh(low, high):
    x, y, z = low
    a, b, c = high
    return dict(vertices=[(x,y,z), (a,y,z), (a,b,z), (x,b,z), (x,y,c), (a,y,c), (a,b,c), (x,b,c)],
                triangles=[(0,2,1), (0,3,2), (4,5,6), (4,6,7), (0,1,5), (0,5,4),
                           (1,2,6), (1,6,5), (2,3,7), (2,7,6), (3,0,4), (3,4,7)])


def tetrahedron(size):
    return dict(vertices=[(0,0,0), (size,0,0), (0,size,0), (0,0,size)],
                triangles=[(1,2,3), (0,3,2), (0,1,3), (0,2,1)])


def _join(first, second, *, inner=False):
    offset = len(first["vertices"])
    return dict(vertices=first["vertices"] + second["vertices"],
                triangles=first["triangles"] + [tuple(offset+i for i in (face[::-1] if inner else face))
                                                for face in second["triangles"]])


def _annulus(radius, height):
    xy = [(x*side,y*side) for side in (radius, 1) for x, y in [(-1,-1),(1,-1),(1,1),(-1,1)]]
    faces = []
    for i in range(4):
        j = (i+1) % 4
        for a,b,c,d in [(i,j,j+8,i+8), (i+4,i+12,j+12,j+4), (i+8,j+8,j+12,i+12), (i,i+4,j+4,j)]:
            faces.extend([(a,b,c), (a,c,d)])
    return dict(vertices=[(*point,z) for z in (0,height) for point in xy], triangles=faces)


def _moved(mesh, variant):
    return dict(mesh, vertices=[variant.point(point) for point in mesh["vertices"]])


def _bounds(variant, low, high):
    coords = list(zip(*(variant.point(xyz) for xyz in product(*zip(low, high, strict=True)))))
    return [*map(min, coords), *map(max, coords)]


def nsr_inputs(identifier, grade, volume, density):
    rows = [dict(block_id=identifier, grades={"Cu": grade}, volume_m3=volume, density_t_per_m3=density)]
    terms = dict(Cu=dict(price_per_payable_unit=100, recovery=.8, payable_fraction=.9, metal_unit="kg",
                         grade_to_metal_units_per_tonne=.01, smelter_deduction_per_recovered_unit=3))
    return rows, terms


def _resource(n, variant, case):
    if n <= 2:
        distance = .5 + n/4
        ids = [variant.rename(k) for k in ("left","right","excluded")]
        samples = [dict(sample_id=key, hole_id=key, xyz=variant.point(xyz), grade=grade)
                   for key, xyz, grade in zip(ids, [(-distance,0,0),(distance,0,0),(0,4,0)], [n,8+n,99])]
        block = dict(center=variant.point((0,0,0)), size_m=[1,1,1], discretization=[1,1,1])
        bearing = variant.azimuth(90)
        model = dict(model="spherical", nugget=.2, partial_sill=.8, ranges_m=[10,7,5],
                     rotation_deg=[bearing,0,0])
        neighborhood = [dict(candidate_id=variant.rename("ellipsoid"), radius=[3,1,1],
                             rotation_deg=[bearing,0,0], min_samples=2, max_samples=2, max_per_hole=1)]

        def covariance(t):
            return .8 * (1 - 1.5*t + .5*t**3)

        variance = 1 + (1+covariance(2*distance/10))/2 - 2*covariance(distance/10)
        return case(f"QKNA paired anisotropic samples {n}", "geostatistics",
                    _pure(compute_qkna, samples, block, model, neighborhood),
                    selected=lambda r: set(r["candidates"][0]["sample_ids"]) == set(ids[:2]),
                    estimate=(("selected",), lambda r: _near(r["candidates"][0]["estimate"], 4+n)
                              and all(_near(w, .5) for w in r["candidates"][0]["weights"])),
                    variance=(("selected",), lambda r: _near(r["candidates"][0]["sigma_ok2"], variance)))
    if n <= 4:
        ids = [variant.rename(str(i)) for i in range(3)]
        grades = [n, n+2, 12-n]
        rows = [dict(sample_id=key, xyz=variant.point((x,.25,.25)), grade=g)
                for key,x,g in zip(ids, (.25,.75,2.25), grades)]
        return case(f"Occupied-cell declustering with clustered grades {grades}", "geostatistics",
                    _pure(cell_declustering, rows, [1], origin=variant.point((0,0,0)), offsets=[[0,0,0]]),
                    occupancy=lambda r: r["scan"][0]["occupied_cells"] == [2],
                    math=lambda r: r["weights"] == dict(zip(ids, (.25,.25,.5)))
                    and _near(r["declustered_mean"], (grades[0]+grades[1])/4 + grades[2]/2))
    if n <= 6:
        identifier, volume, density, grade = variant.rename("block"), n/2, 2.3, n-3
        rows, terms = nsr_inputs(identifier, grade, volume, density)
        net = grade * .01 * .8 * (100*.9 - 3)
        return case(f"NSR with payable and recovered-metal deductions {n}", "resource_value",
                    _pure(compute_block_nsr, rows, terms, currency="USD"),
                    unit_nsr=lambda r: _near(r["blocks"][0]["nsr_per_t"], net),
                    mass_and_value=lambda r: _near(r["tonnes"], density*volume)
                    and _near(r["total_value"], density*volume*net))
    if n == 7:
        probabilities = (1/6, .5, 5/6)
        return case("GSLIB normal scores with ties and weights", "geostatistics",
                    _pure(normal_score_transform_verify, [1,1,4,9], weights=[1,1,2,2]),
                    quantiles=lambda r: all(_near(x["normal_score"], NormalDist().inv_cdf(p))
                                           for x,p in zip(r["transform_table"], probabilities, strict=True)),
                    inverse=lambda r: r["inverse_values"] == [1,1,4,9] and r["monotonic"])
    if n == 8:
        return case("GSLIB indicator CDF bounded isotonic pooling", "geostatistics",
                    _pure(verify_indicator_order_relations, [1,2,3,4], [[-.1,.8,.2,1.2]]),
                    violation=lambda r: (r["order_violation_count"], r["bounds_violation_count"]) == (1,2),
                    projection=lambda r: r["rows"][0]["corrected_cdf"] == [0,.5,.5,1])
    if n == 9:
        source = variant.rename("grade") + ".dat"
        return case("GSLIB NSCORE plan with pinned parameter bytes", "geostatistics",
                    _pure(build_gslib_nscore_spec, source, "normal.dat", "normal.trn", value_column=4,
                          weight_column=5, trim=[-10,100]),
                    parameters=lambda r: r["parameter_text"].splitlines()[3:6] == [source, "4 5", "-10.0 100.0"]
                    and r["native_execution_status"] == "PLANNED",
                    integrity=lambda r: sha256(r["parameter_text"].encode("ascii")).hexdigest() == r["parameter_sha256"])
    return case("GSLIB cross-covariance positive definiteness", "geostatistics",
                _pure(verify_lmc_positive_definite, [[[3,1],[1,3]]]),
                eigenvalues=lambda r: r["matrices"][0]["eigenvalues"] == [2,4],
                disposition=lambda r: r["valid"] and r["matrices"][0]["positive_definite"])


def _surface(n, variant, case):
    if n <= 6:
        rise, road_rise = 1 + n/8, n/8
        sector = variant.rename("north")
        rim = [variant.point(xyz) for xyz in ((0,0,20),(2,0,20),(2,1,20),(0,1,20))]
        geometry = [variant.point(xyz) for xyz in ((0,1,10),(0,3,10+rise),(0,5,10+rise))]
        walls = [dict(zip(("toe","crest","berm_edge"), geometry), section_id=variant.rename("bench"))]
        sectors = [dict(sector_id=key, from_azimuth_deg=variant.azimuth(a), to_azimuth_deg=variant.azimuth(b),
                        max_slope_deg=45, min_berm_width_m=2, max_bench_height_m=2)
                   for key,a,b in ((sector,315,45),(variant.rename("remaining"),45,315))]
        centers = [(0,0,0),(3,0,road_rise),(3,4,road_rise)] if n % 2 else [(0,0,0),(3,4,road_rise)]
        roads = [dict(road_id=variant.rename("haul"), centerline=[variant.point(p) for p in centers])]
        slope, grade = degrees(atan2(rise, 2)), 100*road_rise/(3 if n % 2 else 5)
        return case(f"Pit sector, haul road and surveyed rim {n}", "pit_geometry",
                    _pure(verify_pit_design, walls, sectors, roads, rim,
                          dict(vertices=rim, triangles=[[0,1,2],[0,2,3]]), pit_origin=variant.point((0,0,0)),
                          max_grade_pct=35, min_turn_radius_m=2),
                    slope=lambda r: r["wall_checks"][0]["constraints"]["sector_id"] == sector
                    and _near(r["wall_checks"][0]["slope_deg"], slope),
                    road=lambda r: _near(r["road_checks"][0]["max_observed_grade_pct"], grade),
                    rim=lambda r: r["pass_check"] and all(_near(row["uncovered_m"], 0) for row in r["rim_clip_checks"]))
    side, last_height = n+4, (n-5)/6
    full_lifts = 0 if n == 7 else 1

    def frustum(width, height):
        top = width - 2*height
        return height * (width*width + width*top + top*top) / 3

    target = (frustum(side, 1) if full_lifts else 0) + frustum(side-4*full_lifts, last_height)
    polygon = [variant.point((x,y,0))[:2] for x,y in ((0,0),(side,0),(side,side),(0,side))]
    return case(f"Dump frustum with {full_lifts} full lifts and fractional cap {n}", "dump_capacity",
                _pure(solve_dump_lifts, polygon, target, 1, 45, 1, volume_tolerance_m3=1e-8),
                lift_count=lambda r: r["status"] == "REACHED" and r["lift_count"] == full_lifts+1,
                geometry=(("lift_count",), lambda r: _near(r["lifts"][-1]["height_m"], last_height)
                          and _near(sum(lift["volume_m3"] for lift in r["lifts"]), target)))


def _underground(n, variant, case):
    if n <= 6:
        reach, rise = 8+n, n/8
        node_ids = [variant.rename(key) for key in ("a","b","c","d")]
        nodes = [dict(node_id=key, xyz=variant.point(point)) for key,point in
                 zip(node_ids, [(0,0,0),(reach,0,rise),(reach,reach,rise),(reach,reach,rise+10)])]
        kinds = ("ramp","level","orepass")
        names = [variant.rename(kind) for kind in kinds]
        segments = [dict(segment_id=name, from_node=node_ids[i], to_node=node_ids[i+1], kind=kind,
                         width_m=4+n/4, height_m=4) for i,(name,kind) in enumerate(zip(names,kinds))]
        criteria = {kind: dict(max_grade_pct=grade, min_turn_radius_m=None, min_width_m=4, min_height_m=4)
                    for kind,grade in zip(kinds, (10,2,None))}
        turns = [dict(node_id=node_ids[1], segments=names[:2], min_turn_radius_m=5)]
        return case(f"Ramp, required turn and vertical orepass {n}", "network_geometry",
                    _pure(verify_underground_network, nodes, segments, criteria, required_turns=turns),
                    connectivity=lambda r: r["pass_check"] and r["components"] == [node_ids],
                    grades=lambda r: _near(r["segment_checks"][0]["max_observed_grade_pct"], 100*rise/reach)
                    and r["segment_checks"][2]["max_observed_grade_pct"] is None,
                    turn=lambda r: _near(r["turn_checks"][0]["radius_m"], reach/sqrt(2)))
    offset = (n-6)/5
    ore, waste = variant.rename("ore"), variant.rename("waste")
    blocks = [dict(block_id=key, bounds=_bounds(variant,(i,0,0),(i+1,1,1)),
                   density_t_per_m3=density, nsr_per_t=value)
              for i,(key,density,value) in enumerate(((ore,2,20),(waste,3,2)))]
    shape = _moved(box_mesh((offset,0,0),(1+offset,1,1)), variant)
    stope = dict(shape, stope_id=variant.rename("stope"), target_block_ids=[ore])
    mass = 2*(1-offset) + 3*offset
    return case(f"Stope NSR clipping with overlap fraction {offset:g}", "stope_mass",
                _pure(evaluate_nsr_stopes, blocks, [stope], nsr_cutoff_per_t=10),
                volume=lambda r: r["stopes"][0]["block_coverage_complete"]
                and _near(r["stopes"][0]["modeled_volume_m3"], 1),
                mass=(("volume",), lambda r: _near(r["stopes"][0]["mined_tonnes"], mass)
                      and _near(r["stopes"][0]["dilution_pct"], 300*offset/mass)),
                recovery=(("volume", "mass"), lambda r: _near(r["stopes"][0]["recovery_pct"], 100*(1-offset))))


def _geometry(n, variant, case):
    if n <= 3:
        mesh, volume, shells = box_mesh((0,0,0),(n,2,3)), 6*n, [(0,0)]
        title = f"Closed oriented box {n}"
    elif n <= 5:
        mesh, volume, shells = tetrahedron(n), n**3/6, [(0,0)]
        title = f"Oblique tetrahedron determinant volume {n}"
    elif n <= 7:
        mesh = _join(box_mesh((0,0,0),(n,n,n)), box_mesh((1,1,1),(3,3,3)), inner=True)
        volume, shells = n**3 - 8, [(0,0),(1,0)]
        title = f"Enclosed cavity subtracts signed volume {n}"
    elif n <= 9:
        mesh, volume, shells = _annulus(2,n-6), 12*(n-6), [(0,1)]
        title = f"Through-hole solid with genus one {n}"
    else:
        mesh = _join(box_mesh((0,0,0),(1,1,1)), box_mesh((3,3,3),(5,5,5)))
        volume, shells = 9, [(0,0),(0,0)]
        title = "Disjoint solids retain two exterior components"
    return case(title, "solid_topology", _pure(inspect_solid_topology, **_moved(mesh, variant)),
                oriented_closed=lambda r: r["valid"] and r["closed"] and r["manifold"],
                topology=lambda r: sorted((item["nesting_depth"],item["genus"]) for item in r["shells"]) == shells
                and all(item["euler_characteristic"] == 2-2*item["genus"] for item in r["shells"]),
                volume=lambda r: _near(r["signed_volume_m3"], volume))


SPATIAL_REFERENCE = dict(horizontal_crs_epsg="EPSG:32650", horizontal_crs_wkt2=None, vertical_datum="AHD",
                         axis_order="E_N_Z_UP", handedness="right_handed", xy_unit="metre", z_unit="metre",
                         coord_epoch=None, dip_convention="negative_down", dxf_insunits=6,
                         coordinates_scaled_on_export=False,
                         local_grid_transform=dict(status="NONE", parameters_ref=None, evidence_sha256=None))


def _atlas(_context, root, *, args, verify_handoff, corrupt_reopen=False):
    result = plan_batch_section_atlas(root=root, **args)
    if not verify_handoff:
        return result
    artifacts, reopened, reopened_sha = {}, {}, {}
    for section in result["sections"]:
        identifier = section["section_id"]
        artifacts[identifier] = {}
        for role, path in section["planned_files"].items():
            data = f"Synthetic artifact {identifier} {role}".encode("ascii")
            export = root / path
            export.parent.mkdir(parents=True, exist_ok=True)
            export.write_bytes(data)
            digest = sha256(data).hexdigest()
            artifacts[identifier][role] = dict(sha256=digest, bytes=len(data))
            key = f"{identifier}/{role}"
            reopened[key] = f"reopened/{export.name}"
            reopened_sha[key] = digest
            target = root / reopened[key]
            target.parent.mkdir(exist_ok=True)
            target.write_bytes(data)
    result = plan_batch_section_atlas(root=root, handoff_artifacts=artifacts, **args)
    path = "runs/handoff.json"
    seal = geo_icd.write_manifest(root, path, **result["handoff"]["export_fields"])["sha256"]
    receipt = dict(schema="geo-icd-receipt/v1", manifest_sha256=seal, consumer=dict(name="fixture",version="1"),
                   status="accepted", transform_applied="IDENTITY", imported_counts={"sections": result["section_count"]},
                   max_position_error_m=0, dropped_or_renamed_fields=[], reopened_sha256=reopened_sha,
                   rejection_reasons=[])
    if corrupt_reopen:
        (root / next(iter(reopened.values()))).write_bytes(b"altered consumer copy")
    accepted = geo_icd.validate_consumer_receipt(root, path, seal, receipt, reopened_files=reopened)
    return dict(result, receipt=accepted, seal_matches=sha256((root/path).read_bytes()).hexdigest() == seal)


def _survey(n, variant, case):
    if n <= 5:
        origin = (100,200,30)
        a, b = (variant.rename(value) for value in ("control","free"))
        stations = [dict(station_id=a, fixed=True, xyz=variant.point(origin)), dict(station_id=b, fixed=False)]
        separation = .2+n/50
        vectors = [variant.vector((n,3,4)), variant.vector((n+separation,3,4))]
        observations = [dict(observation_id=variant.rename(str(i)), from_station=a, to_station=b,
                             dx=x, dy=y, dz=z, sigma_m=[.2,.2,.2])
                        for i,(x,y,z) in enumerate(vectors)]
        expected = variant.point((100+n+separation/2,203,34))
        return case(f"3D network adjustment with two independent XYZ observations {n}", "survey_adjustment",
                    _pure(adjust_survey_network_3d, stations, observations,
                          horizontal_datum="EPSG:32650", vertical_datum="AHD"),
                    coordinates=lambda r: all(_near(x,y) for x,y in zip(r["stations"][b]["xyz"], expected, strict=True)),
                    uncertainty=lambda r: _near(r["prior_coordinate_covariance_m2"][2][2], .02)
                    and r["degrees_of_freedom"] == 3,
                    chi_square=lambda r: r["statistical_pass"] and _near(r["chi_square"]["statistic"],
                                                                         2*(separation/2/.2)**2))
    width, length, scale = 25+3*(n-6), 12+n, 500 if n % 2 else 1000
    bounds = _bounds(variant, (0,0,0), (width,length,1))
    count = ceil(width/10)
    args = dict(corridor_bounds=[bounds[i] for i in (0,1,3,4)], azimuth_deg=variant.azimuth(0), spacing_m=10,
                scale=scale, template_id=variant.rename("a3"), spatial_reference=SPATIAL_REFERENCE,
                output_dir="runs/atlas")
    verify = n >= 9
    return case(f"Scaled section atlas {'and pinned consumer receipt' if verify else 'plan'} {n}", "atlas_handoff",
                partial(_atlas, args=args, verify_handoff=verify),
                geometry=lambda r: r["section_count"] == count and all(_near(row["section_length_m"], length)
                                                                        for row in r["sections"]),
                plotting=lambda r: all(_near(row["plotted_width_mm"], 1000*length/scale) for row in r["sections"]),
                handoff=lambda r: (r["handoff"]["manifest"]["schema"] == "geo-icd/v1" and r["seal_matches"]
                                   and r["receipt"]["status"] == "accepted") if verify else
                r["handoff"]["status"] == "AWAITING_EXPORTED_ARTIFACTS")


async def _mining_ir(_context, root, *, size, variant, dry):
    artifact = root / (variant.rename("segments") + ".str")
    with artifact.open("w", encoding="gb18030", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["Benchmark strings", "", "Synthetic vertices"])
        writer.writerow([0, 0, 0, 0, 0, 0, 0])
        for index in range(size,0,-1):
            for point in ((index+.25,index+.5,index+.75),(index+.25,index+2.5,index+2.75)):
                x,y,z = variant.point(point)
                writer.writerow([index,y,x,z,"label"])
        writer.writerow([0,0,0,0,"END"])
    pinned_hash = sha256(artifact.read_bytes()).hexdigest()
    authority = CapabilityAuthority()
    cap = authority.issue(principal="benchmark", workspace_generation=0, scope=STR_SCOPE,
                          allowed_ops={QUERY}, resource=ImmutableArtifact.pin(artifact, pinned_hash))
    ir = dict(schema=SCHEMA, capabilities={"target": cap.token}, dry_run=dry, steps=[
        {"call": QUERY, "args": {"target": {"capability": "target"}}, "as": "segments"},
        {"for_each": "segments", "as": "segment", "order_by": ["string_id","segment_index"], "max_items": size,
         "steps": [dict(aggregate="points", reducer="sum", value={"ref":"segment.point_count"})]},
    ], budgets=dict(max_native_calls=1, max_return_bytes=4096, per_call_timeout_sec=5, max_wall_sec=10))
    compiled = compile_ir(ir, authority, principal="benchmark", workspace_generation=0)
    result = await execute_ir(compiled, authority, LocalMiningBackend(root, "a"*32))
    return dict(result, source_unchanged=sha256(artifact.read_bytes()).hexdigest() == pinned_hash)


def _scan_blocks(_context, root, *, size, batch_rows, variant):
    artifact = root / (variant.rename("blocks") + ".csv")
    with artifact.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["x","y","z","grade"])
        writer.writerows((*variant.point((i,0,0)), i%7) for i in range(size))
    layout = CsvLayout(columns={"grade": CsvColumn("int")})
    reader = BlockModelReader.open(artifact, NATIVE_CSV, layout=layout)
    count, total_grade, batch_sizes = 0, 0, []
    mapping = True
    for batch in reader.scan(projection=["x","y","z","grade"], batch_rows=batch_rows):
        batch_sizes.append(len(batch))
        for row in batch:
            mapping &= (row["x"],row["y"],row["z"]) == tuple(variant.point((count,0,0)))
            count += 1
            total_grade += row["grade"]
    return dict(count=count, total_grade=total_grade, batch_sizes=batch_sizes, mapping=mapping)


def _data(n, variant, case):
    if n <= 4:
        size = (1,7,49,128)[n-1]
        dry = n == 1
        return case(f"Mining IR {'static effect plan' if dry else 'bounded segment aggregation'} {size}", "mining_ir",
                    partial(_mining_ir, size=size, variant=variant, dry=dry),
                    native_budget=lambda r: r["max_native_calls" if dry else "native_calls"] == 1,
                    result=lambda r: r["possible_effects"] == ["read_str"] if dry else r["aggregates"]["points"] == 2*size,
                    source_preserved=lambda r: r["source_unchanged"])
    size, batch = (257,512,1025,2579,7681,20001)[n-5], (64,128,256,512,2048,4096)[n-5]
    quotient, remainder = divmod(size, batch)
    periods, tail = divmod(size, 7)
    return case(f"Typed block sidecar streaming {size} rows", "sidecar_streaming",
                partial(_scan_blocks, size=size, batch_rows=batch, variant=variant),
                batches=lambda r: r["batch_sizes"] == [batch]*quotient + ([remainder] if remainder else []),
                inventory=lambda r: r["count"] == size and r["mapping"],
                grade_checksum=lambda r: r["total_grade"] == 21*periods + tail*(tail-1)//2)


def engineering_cases(seed):
    builders = (_resource, _surface, _underground, _geometry, _survey, _data)
    for role_index, (role, build) in enumerate(zip(ROLES, builders, strict=True)):
        for role_number in range(1, 11):
            number = 10*role_index + role_number
            variant = Isomorph.from_seed(seed, f"T2-{number:03}")
            yield build(role_number, variant, partial(_case, 2, number, role))
