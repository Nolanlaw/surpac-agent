"""Phase 6 direct block-reader, drill geometry and release runtime contracts."""

from contextlib import closing
from hashlib import sha256
from io import BytesIO
import json
import math
from pathlib import Path
from struct import pack
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tools")]

import prepare_release_runtime
from agent_mcp import AgentMCP
from surpac_bridge.diagnostics import OperationRejected
from surpac_bridge.drill_pattern_geometry import design_drill_pattern_geometry
from surpac_bridge.mining_ir import BLOCK_SCAN, BLOCK_SCOPE, SCHEMA
from surpac_bridge.sidecar_blockmodel import MDL_BINARY_V1_V3_V4, MDL_PROBE, UNREGISTERED, BlockModelReader

MODEL = ROOT / "examples/stope_optimizer/sso_synthetic.mdl"
DRILL_GEOMETRY = "drill_pattern.design_geometry@1"
AUDIT = b"\xff\xff\xff\xf0\r\n!AA!\r\naudit data"
ROTATION = (0, -1, 0, 0, 1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)
BENCH = dict(mode="bench_grid", polygon_xy=[[0, 0], [4, 0], [4, 4], [0, 4]],
             row_spacing_m=2, hole_spacing_m=2, bearing_deg=90, bench_top_z=110, bench_toe_z=100,
             subdrill_m=1)
FAN = dict(mode="ring_fan", pivot_xyz=[10, 20, 30], ring_azimuth_deg=0,
           start_angle_deg=-90, end_angle_deg=90, angle_step_deg=90, target_radius_m=5)


def cstring(value):
    return value.encode("gb18030") + b"\0"


def attribute(version, name, atype, default, *, adec=2):
    fields = cstring(name)
    if version != "1.0":
        fields += pack(">Ii", 0, adec)
    data = cstring(default) if atype == 3 else pack({1: ">i", 2: ">d", 4: ">i", 18: ">f"}[atype], default)
    return fields + pack(">I", atype) + data + (cstring("属性") if version != "1.0" else b"")


def mdl(*, version="4.0", flags=1, levels=(2, 2, 2), origin=(10, 20, 30), extents=(8, 16, 32),
        matrix=None, attributes=(), groups=(), records=b""):
    header = f"### Block Model ###\nVersion {version}\n".encode("ascii")
    header += b"Rotated\n\0" if matrix is not None else b"\0"
    header += cstring("模型.mdl") + cstring("测试")
    if version == "4.0":
        header += pack(">I", flags)
    header += pack(">4I", 1, *levels) if version == "4.0" and flags == 2 else pack(">2I", 1, levels[0])
    header += pack(">6d", *origin, *extents)
    if version == "4.0":
        header += pack(">3d", *extents)
    if matrix is not None:
        header += pack(">16d", *matrix)
    if version == "4.0":
        header += pack(">I", 0)
    header += pack(">I", len(attributes)) + b"".join(attributes)
    if version == "4.0":
        header += pack(">I", len(groups))
        for group in groups:
            header += pack(">I", len(group)) + b"".join(map(cstring, group))
    return header + records


class MdlBinaryTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.path = Path(workspace.name) / "fixture.mdl"

    def open_mdl(self, data, **options):
        self.path.write_bytes(data)
        return BlockModelReader.open(self.path, MDL_BINARY_V1_V3_V4, **options)

    def test_native_fixture_and_probe_compatibility(self):
        self.assertEqual(MDL_BINARY_V1_V3_V4, "mdl_binary_v1_v3_v4_verified")
        reader = BlockModelReader.open(MODEL, MDL_BINARY_V1_V3_V4)
        self.assertEqual(list(reader.scan()), [[dict(x=1020, y=2020, z=120, dx=40, dy=40, dz=40,
                                                   score=10.0, unit_mass=1.0, review_cat=0)]])
        self.assertTrue(reader.probe()["has_audit_trail"])
        probe = BlockModelReader.open(MODEL, MDL_PROBE)
        header = probe.probe()
        self.assertEqual(header["record_layout"], "UNREGISTERED")
        self.assertEqual(header["record_offset"], 397)
        self.assertEqual(tuple(header["max_lvls"]), (4, 4, 4))
        with self.assertRaisesRegex(OperationRejected, UNREGISTERED):
            list(probe.scan())

    def test_legacy_probe_accepts_unregistered_v4_prefix_only(self):
        data = b"### Block Model ###\nVersion 4.0\n\0opaque.mdl\0description\0\x01"
        self.path.write_bytes(data)
        legacy = BlockModelReader.open(self.path, MDL_PROBE).probe()
        self.assertEqual((legacy["model_name"], legacy["record_layout"]), ("opaque.mdl", "UNREGISTERED"))
        with self.assertRaisesRegex(OperationRejected, UNREGISTERED):
            BlockModelReader.open(self.path, MDL_BINARY_V1_V3_V4)

    def test_v1_v3_msb_keys_and_v4_lsb_keys_with_numeric_types(self):
        for version, key in (("1.0", 0x2A2), ("3.0", 0x2A2), ("4.0", 0x152)):
            with self.subTest(version=version):
                attributes = (attribute(version, "flag", 4, 11), attribute(version, "grade", 2, 0, adec=-1),
                              attribute(version, "short_real", 18, 0))
                reader = self.open_mdl(mdl(version=version, attributes=attributes,
                                           records=pack(">Iidf", key, -7, -13.125, -0.0)))
                batch, = reader.scan()
                row, = batch
                self.assertEqual(row, dict(x=15, y=26, z=50, dx=2, dy=4, dz=8,
                                           flag=-7, grade=-13.125, short_real=-0.0))
                self.assertEqual(pack(">f", row["short_real"]), b"\x80\0\0\0")
                metadata = reader.probe()
                self.assertEqual((metadata["version"], metadata["model_name"], metadata["description"]),
                                 (version, "模型.mdl", "测试"))
                self.assertEqual(metadata["attributes"][1]["adec"], 0 if version == "1.0" else -1)
                self.assertFalse(metadata["has_audit_trail"])
                self.assertEqual(metadata["record_end"], self.path.stat().st_size)

    def test_anisotropic_keys_at_bit_31_and_in_high_word(self):
        audit_8b = b"\xff\xff\xff\xf0\xff\xff\xff\xff\xce\r\n!AA!\r\naudit data"
        for levels, key, extents, expected, trailer in (
            ((10, 9, 9), (0x8000000A, 0), (1024, 512, 512), (11.5, 20.5, 30.5, 1, 1, 1), AUDIT),
            ((11, 9, 9), (0x8000000B, 1), (2048, 512, 1024), (13.5, 20.5, 31, 1, 1, 2), audit_8b),
        ):
            with self.subTest(levels=levels):
                reader = self.open_mdl(mdl(flags=2, levels=levels, extents=extents, records=pack(">2I", *key) + trailer))
                batch, = reader.scan()
                self.assertEqual(batch, [dict(zip(("x", "y", "z", "dx", "dy", "dz"), expected))])
                self.assertEqual(reader.probe()["key_size"], 8)
                self.assertTrue(reader.probe()["has_audit_trail"])

    def test_rotation_is_about_origin_and_bounds_stay_in_world_xyz(self):
        for version in ("1.0", "3.0", "4.0"):
            with self.subTest(version=version):
                reader = self.open_mdl(mdl(version=version, matrix=ROTATION, records=pack(">I", 0)))
                bounds = [(2, 24, 46), (2, 24, 46)]
                self.assertEqual(list(reader.scan(projection=("x", "y", "z"), bounds=bounds)),
                                 [[dict(x=2, y=24, z=46)]])
                self.assertEqual(list(reader.scan(bounds=[(14, 28, 46), (14, 28, 46)])), [])
                local = BlockModelReader.open(reader.artifact, MDL_BINARY_V1_V3_V4, world_coordinates=False)
                self.assertEqual(list(local.scan(projection=("x", "y", "z"), bounds=bounds)),
                                 [[dict(x=14, y=28, z=46)]])

    def test_shared_string_table_calculated_attributes_and_groups(self):
        version = "4.0"
        attributes = (attribute(version, "kind", 3, ""), cstring("derived") + pack(">Ii", 1, 4) + cstring("grade * 2"),
                      attribute(version, "other", 3, ""), attribute(version, "grade", 18, 0))
        first = pack(">Ii", 0x01, -1) + cstring("矿石") + pack(">if", 1, 1.25)
        second = pack(">Ii", 0x11, -2) + cstring("夹石") + pack(">if", 1, 2.5)
        third = pack(">Iiif", 0x21, 2, 2, 5)
        reader = self.open_mdl(mdl(attributes=attributes, groups=(("kind", "derived"), ("other",)),
                                   records=first + second + third + AUDIT))
        self.assertEqual(list(reader.scan(projection=["other", "kind"],
                                          bounds=[(0, 0, 0), (100, 100, 100)],
                                          filter_fn=lambda row: row["kind"] == "夹石", batch_rows=1)),
                         [[dict(other="矿石", kind="夹石")], [dict(other="夹石", kind="夹石")]])
        self.assertEqual(list(reader.scan(projection=["other"], bounds=[(0, 0, 50), (100, 100, 60)])),
                         [[dict(other="矿石")]])
        metadata = reader.probe()
        self.assertEqual(metadata["calculated_attributes"], (dict(name="derived", adec=4, expression="grade * 2"),))
        self.assertEqual(metadata["attribute_groups"], (("kind", "derived"), ("other",)))
        self.assertEqual(self.path.read_bytes()[metadata["record_end"]:], AUDIT)
        with self.assertRaisesRegex(ValueError, "Unknown projection"):
            list(reader.scan(projection=["derived"]))

    def test_audit_sentinel_and_tag_bytes_inside_float_payload(self):
        attributes = tuple(attribute("4.0", name, 2, 0) for name in ("one", "two"))
        payload = b"\x3f\xf0\xff\xff\xff\xf0\r\n!AA!\r\n\0\0"
        reader = self.open_mdl(mdl(attributes=attributes, records=pack(">I", 0) + payload))
        batch, = reader.scan()
        row, = batch
        self.assertEqual(pack(">2d", row["one"], row["two"]), payload)
        self.assertFalse(reader.probe()["has_audit_trail"])

    def test_unregistered_versions_and_invalid_geometry_fail_at_open(self):
        for data in (mdl(version="2.0"), mdl(version="2.1"), b"### Block Model ###\nFree Model\n\0",
                     b"\x1f\x8b" + mdl(), mdl(flags=3), mdl(extents=(8, 0, 32)), mdl(origin=(10, math.inf, 30)),
                     mdl(matrix=(2, *ROTATION[1:])), mdl(matrix=(-1, 0, 0, 0, 0, 1, 0, 0,
                                                               0, 0, 1, 0, 0, 0, 0, 1)),
                     mdl(attributes=(cstring("flag") + pack(">Ii", 2, 0),)),
                     mdl(attributes=(cstring("flag") + pack(">IiI", 0, 0, 99),))):
            with self.subTest(prefix=data[:40]), self.assertRaisesRegex(OperationRejected, UNREGISTERED):
                self.open_mdl(data)

    def test_invalid_string_indices_fail_before_a_row_is_emitted(self):
        attributes = (attribute("4.0", "code", 3, ""),)
        for index in (0, -3, 1):
            with self.subTest(index=index):
                reader = self.open_mdl(mdl(attributes=attributes, records=pack(">Ii", 0, index) + cstring("orphan")))
                with self.assertRaisesRegex(OperationRejected, "Invalid MDL string table index"):
                    next(reader.scan(batch_rows=1))

    def test_truncated_data_bad_depth_and_unframed_trailer_reject(self):
        attributes = (attribute("4.0", "density", 2, 0),)
        record = pack(">Id", 0, 2.25)
        for payload, cause in (
            (record[:-1], "Truncated MDL field"),
            (pack(">I", 3) + record[4:], "depth exceeds"),
            (record + b"xx", "Truncated MDL block key"),
            (record + b"\xff\xff\xff\xf0garbage", "Invalid MDL audit trailer"),
        ):
            with self.subTest(cause=cause):
                reader = self.open_mdl(mdl(attributes=attributes, records=payload))
                with self.assertRaisesRegex(OperationRejected, cause):
                    list(reader.scan())

    def test_immutable_mdl_checks_between_batches(self):
        reader = self.open_mdl(mdl(records=pack(">II", 0, 1)))
        with closing(reader.scan(batch_rows=1)) as batches:
            next(batches)
            with self.path.open("ab") as stream:
                stream.write(b"x")
            with self.assertRaisesRegex(ValueError, "Immutable artifact changed"):
                next(batches)


class DrillGeometryTests(unittest.TestCase):
    def test_staggered_rows_and_polygon_exclusion(self):
        staggered = design_drill_pattern_geometry(**dict(BENCH, pattern="staggered"))
        self.assertEqual(staggered["hole_count"], 8)
        self.assertEqual([row["collar_xyz"][:2] for row in staggered["holes"] if row["row_index"] == 1],
                         [(1, 2), (3, 2)])
        polygon = dict(exterior=BENCH["polygon_xy"], holes=[[[1, 1], [3, 1], [3, 3], [1, 3]]])
        clipped = design_drill_pattern_geometry(**dict(BENCH, polygon_xy=polygon, hole_spacing_m=1, row_spacing_m=1))
        expected = [(x, y) for y in range(4, -1, -1) for x in range(5) if not (1 <= x <= 3 and 1 <= y <= 3)]
        self.assertEqual([row["collar_xyz"][:2] for row in clipped["holes"]], expected)
        self.assertEqual(clipped["polygon_area_m2"], 12)
        self.assertEqual(clipped["bounding_box"], (0, 0, 4, 4))

    def test_dtm_collar_and_inclined_toe(self):
        options = {key: value for key, value in BENCH.items() if key != "bench_top_z"}
        dtm = dict(vertices=[[0, 0, 101], [4, 0, 105], [4, 4, 113], [0, 4, 109]],
                   triangles=[[0, 1, 2], [0, 2, 3]])
        result = design_drill_pattern_geometry(**options, surface_dtm=dtm, dip_deg=-45, azimuth_deg=90)
        first = result["holes"][0]
        self.assertEqual(first["collar_xyz"], (0, 4, 109))
        self.assertEqual(first["collar_source"], "surface_dtm")
        self.assertEqual(first["vertical_depth_m"], 10)
        self.assertAlmostEqual(first["geometric_length_m"], 10 * math.sqrt(2))
        self.assertAlmostEqual(first["toe_xyz"][0], 10)
        self.assertEqual(first["toe_xyz"][1:], (4, 99))
        self.assertEqual(result["holes"][4]["collar_xyz"], (2, 2, 107))
        with self.assertRaisesRegex(ValueError, "outside the surface DTM"):
            design_drill_pattern_geometry(**options, surface_dtm=dict(dtm, triangles=[[0, 1, 2]]))

    def test_ring_fan_angles_and_individual_lengths(self):
        result = design_drill_pattern_geometry(**FAN)
        self.assertEqual([row["toe_xyz"] for row in result["holes"]], [(10, 20, 25), (15, 20, 30), (10, 20, 35)])
        self.assertEqual([row["dip_deg"] for row in result["holes"]], [-90, 0, 90])
        self.assertEqual(result["total_geometric_drilling_m"], 15)
        options = {key: value for key, value in FAN.items() if key not in ("angle_step_deg", "target_radius_m")}
        options.update(ring_azimuth_deg=90, start_angle_deg=-30, end_angle_deg=30,
                       hole_count=3, target_lengths_m=[2, 5, 8])
        result = design_drill_pattern_geometry(**options)
        self.assertEqual(result["total_geometric_drilling_m"], 15)
        first, middle, last = result["holes"]
        self.assertEqual(middle["toe_xyz"], (10, 15, 30))
        self.assertAlmostEqual(first["toe_xyz"][1], 20 - math.sqrt(3))
        self.assertAlmostEqual(first["toe_xyz"][2], 29)
        self.assertAlmostEqual(last["toe_xyz"][1], 20 - 4 * math.sqrt(3))
        self.assertAlmostEqual(last["toe_xyz"][2], 34)

    def test_qa_reports_only_measured_deviations(self):
        observed = [
            dict(hole_id="DH-001", collar_xyz=[13, 24, 30], toe_xyz=[10, 20, 37]),
            dict(hole_id="DH-002", collar_xyz=[10, 20, 30]),
            dict(hole_id="DH-EXTRA", collar_xyz=[0, 0, 0]),
        ]
        qa = design_drill_pattern_geometry(**FAN, surveyed_holes=observed,
                                           collar_tolerance_m=5, toe_tolerance_m=10)["survey_qa"]
        self.assertAlmostEqual(qa["collar_rms_m"], math.sqrt(25 / 2))
        self.assertEqual((qa["toe_rms_m"], qa["max_collar_deviation_m"], qa["max_toe_deviation_m"]), (12, 5, 12))
        self.assertEqual(qa["per_hole"], [
            dict(hole_id="DH-001", collar_deviation_m=5, toe_deviation_m=12),
            dict(hole_id="DH-002", collar_deviation_m=0, toe_deviation_m=None),
            dict(hole_id="DH-003", collar_deviation_m=None, toe_deviation_m=None),
        ])
        self.assertEqual(qa["missing_hole_ids"], ["DH-003"])
        self.assertEqual(qa["missing_toe_hole_ids"], ["DH-002", "DH-003"])
        self.assertEqual(qa["unmatched_survey_hole_ids"], ["DH-EXTRA"])
        self.assertEqual(qa["over_tolerance"], [dict(hole_id="DH-001", endpoints=["toe"])])
        missing = design_drill_pattern_geometry(**FAN, surveyed_holes=[])["survey_qa"]
        self.assertIsNone(missing["toe_rms_m"])
        self.assertIsNone(missing["max_toe_deviation_m"])

    def test_direct_call_rejects_nested_energetic_keys(self):
        with self.assertRaisesRegex(OperationRejected, "SURPAC_E403_EXPLOSIVE_DESIGN_PROHIBITED"):
            design_drill_pattern_geometry(**FAN, surveyed_holes=[{"hole_id": "DH-001", "CHARGE_kg": 0}])


class RuntimeSqliteTests(unittest.TestCase):
    def test_release_version_floor(self):
        verify = getattr(prepare_release_runtime, "verify_runtime_sqlite_version", None)
        self.assertTrue(callable(verify), "Release runtime lacks its SQLite version gate")
        for version in ((3, 45, 1), (3, 50, 4), (3, 50, 7), (3, 51, 2)):
            with self.subTest(version=version), self.assertRaisesRegex(RuntimeError, r"3\.51\.3"):
                verify(version)
        for version in ((3, 51, 3), (3, 53, 1)):
            with self.subTest(version=version):
                self.assertEqual(verify(version), ".".join(map(str, version)))

    def test_embedded_sqlite_gate_controls_the_build_receipt(self):
        archive = BytesIO()
        with ZipFile(archive, "w") as package:
            package.writestr("python.exe", b"offline test only")
        raw = archive.getvalue()
        runtime = prepare_release_runtime
        for version in ((3, 51, 2), (3, 51, 3)):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as scratch:
                root = Path(scratch)
                output = root / "runtime"
                observed = dict(python="embedded 3.13", shapely="2.1", geos="3.13", sqlite_version_info=version)
                pip = subprocess.CompletedProcess([], 0, stdout="", stderr="")
                probe = subprocess.CompletedProcess([], 0, stdout=json.dumps(observed), stderr="")
                with (patch.object(runtime, "SHA256", sha256(raw).hexdigest()),
                      patch.object(runtime.urllib.request, "urlopen", return_value=BytesIO(raw)),
                      patch.object(runtime.subprocess, "run", side_effect=[pip, probe]) as run):
                    receipt = root / "runtime-build.json"
                    if version < (3, 51, 3):
                        with self.assertRaisesRegex(RuntimeError, "WAL-reset release gate"):
                            runtime.prepare(output)
                        self.assertFalse(receipt.exists())
                    else:
                        report = runtime.prepare(output)
                        self.assertEqual(json.loads(receipt.read_text(encoding="utf-8")), report)
                        self.assertIs(report["sqlite_wal_safe"], True)
                        self.assertEqual(report["sqlite_version"], "3.51.3")
                    self.assertEqual(run.call_args.args[0][0], str(output / "python.exe"))
                    self.assertIn("sqlite3.sqlite_version_info", run.call_args.args[0][-1])


class Phase6McpTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        self.agent = AgentMCP(self.root, profile="core")

    async def run_operation(self, op_id, arguments, key):
        return await self.agent.call_tool("surpac_operation_run",
                                          dict(op_id=op_id, arguments=arguments, idempotency_key=key))

    async def test_drill_geometry_uses_the_core_operation_route(self):
        discovery = await self.agent.call_tool("surpac_discover", dict(group="drill_pattern"))
        self.assertEqual([row["op_id"] for row in discovery.structuredContent["operations"]], [DRILL_GEOMETRY])
        description = await self.agent.call_tool("surpac_describe_operation", dict(op_id=DRILL_GEOMETRY))
        self.assertEqual(description.structuredContent["operation"]["side_effects"], [])
        reply = await self.run_operation(DRILL_GEOMETRY, BENCH, "bench-grid")
        self.assertFalse(reply.isError, reply.structuredContent)
        pattern = reply.structuredContent["result"]
        self.assertEqual(pattern["hole_count"], 9)
        self.assertEqual(pattern["total_geometric_drilling_m"], 99)
        hole = pattern["holes"][0]
        self.assertEqual(tuple(hole["collar_xyz"]), (0, 4, 110))
        self.assertEqual(tuple(hole["toe_xyz"]), (0, 4, 99))
        self.assertFalse((self.root / "runs").exists())

    async def test_geometry_rejects_energetic_keys_before_schema_validation(self):
        for key in ("explosive", "charge_kg", "Delay_Ms", "detonator", "PowderFactor", "stemming_charge"):
            params = (dict(BENCH, **{key: 0}) if key != "Delay_Ms" else
                      dict(BENCH, surveyed_holes=[{"hole_id": "DH-R001-C001", "nested": [{key: 0}]}]))
            with self.subTest(key=key):
                reply = await self.run_operation(DRILL_GEOMETRY, params, "blocked-field")
                self.assertTrue(reply.isError)
                diagnostic = reply.structuredContent["diagnostic"]
                self.assertEqual(diagnostic["code"], "SURPAC_E403_EXPLOSIVE_DESIGN_PROHIBITED")
                self.assertIn("blast.audit_approved@1", diagnostic["cause"])
        reply = await self.run_operation(DRILL_GEOMETRY, dict(BENCH, extra_geometry=0), "unknown-field")
        self.assertEqual(reply.structuredContent["diagnostic"]["code"], "SURPAC_E422_OPERATION_ARGUMENTS")

    async def test_pinned_mdl_stage_issue_and_ir_block_scan(self):
        batch_id = "phase6-mdl"
        source = await self.agent.call_tool("surpac_stage_artifacts",
                                            dict(batch_id=batch_id, files={"blocks": str(MODEL)}))
        self.assertFalse(source.isError, source.structuredContent)
        staged, = source.structuredContent["result"]["files"]
        args = dict(batch_id=batch_id, role="blocks", expected_sha256=staged["sha256"],
                    scope=BLOCK_SCOPE, allowed_ops=[BLOCK_SCAN])
        issued = await self.run_operation("mining.capability.issue@1", args, "mdl-capability")
        self.assertFalse(issued.isError, issued.structuredContent)
        token = issued.structuredContent["result"]["capability"]
        ir = dict(schema=SCHEMA, capabilities=dict(model=token),
                  budgets=dict(max_native_calls=1, max_return_bytes=4096, per_call_timeout_sec=8, max_wall_sec=20),
                  steps=[{"call": BLOCK_SCAN, "as": "scan", "args": {
                      "target": {"capability": "model"}, "bounds": [[1020, 2020, 120], [1020, 2020, 120]],
                      "where": {"field": "score", "op": "eq", "value": 10.0},
                  }}, dict(aggregate="rows", reducer="sum", value={"ref": "scan.count"})])
        reply = await self.run_operation("mining.ir.run@2", dict(ir=ir), "mdl-filter")
        self.assertFalse(reply.isError, reply.structuredContent)
        self.assertEqual(reply.structuredContent["result"]["aggregates"], dict(rows=1))
        bad_pin = await self.run_operation("mining.capability.issue@1", dict(args, expected_sha256="0" * 64), "bad-pin")
        self.assertEqual(bad_pin.structuredContent["diagnostic"]["code"], "SURPAC_E412_PHASE2_ARTIFACT")

    async def test_stdio_transport_runs_scipy_phase3_without_windows_pipe_deadlock(self):
        import asyncio
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        params = StdioServerParameters(
            command=sys.executable,
            cwd=str(self.root),
            args=["-X", "utf8", "-B", str(ROOT / "tools" / "agent_mcp.py"), "--profile", "core"],
        )
        calls = (
            ("geostat.qkna@1", "stdio-qkna", {
                "samples": [
                    {"sample_id": "s1", "hole_id": "h1", "xyz": [-1, 0, 0], "grade": 2.0},
                    {"sample_id": "s2", "hole_id": "h2", "xyz": [1, 0, 0], "grade": 6.0},
                ],
                "block": {"center": [0, 0, 0], "size_m": [1, 1, 1], "discretization": [1, 1, 1]},
                "variogram": {"model": "spherical", "nugget": 0.2, "partial_sill": 0.8, "ranges_m": [10, 10, 10]},
                "neighborhoods": [{"candidate_id": "c1", "radius": 5, "min_samples": 2, "max_samples": 2, "max_per_hole": 1}],
            }),
            ("survey.adjust_3d@1", "stdio-survey", {
                "stations": [
                    {"station_id": "BM1", "fixed": True, "xyz": [0, 0, 0]},
                    {"station_id": "BM2", "fixed": True, "xyz": [100, 0, 0]},
                    {"station_id": "ST1", "fixed": False},
                ],
                "observations": [
                    {"observation_id": "O1", "from_station": "BM1", "to_station": "ST1", "dx": 50, "dy": 40, "dz": 10, "sigma_m": [0.01, 0.01, 0.01]},
                    {"observation_id": "O2", "from_station": "BM2", "to_station": "ST1", "dx": -50, "dy": 40, "dz": 10, "sigma_m": [0.01, 0.01, 0.01]},
                ],
                "horizontal_datum": "CGCS2000",
                "vertical_datum": "1985_National_Height",
            }),
            ("openpit.solve_dump@1", "stdio-dump", {
                "base_polygon": [[0, 0], [100, 0], [100, 100], [0, 100]],
                "target_volume_m3": 50000,
                "lift_height_m": 10,
                "slope_deg": 37,
                "berm_width_m": 5,
            }),
        )
        async with asyncio.timeout(25), stdio_client(params) as (rx, tx), ClientSession(rx, tx) as sess:
            await sess.initialize()
            for op_id, key, arguments in calls:
                reply = await sess.call_tool("surpac_operation_run",
                                             {"op_id": op_id, "idempotency_key": key, "arguments": arguments})
                self.assertFalse(reply.isError, (op_id, reply.structuredContent))
                self.assertTrue(reply.structuredContent["ok"], (op_id, reply.structuredContent))
