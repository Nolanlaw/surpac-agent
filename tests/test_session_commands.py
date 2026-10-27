"""Object snapshots, native candidates and repeat protection through public calls."""
import copy
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest

_tmp = Path(__file__).resolve().parents[1] / ".tmp_test"
_tmp.mkdir(exist_ok=True)
tempfile.tempdir = str(_tmp)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from surpac_bridge.session_commands import (
    SessionCommands,
    read_native_string,
    write_native_string,
    build_drawing_rows,
)


class NativeFixture:
    def __init__(self):
        self.layers = {"base": [dict(string_id=1, segment_index=0, point_index=i,
            x=float(i * 10), y=20.0, z=30.0, d1="解释", d2="", d3="") for i in range(3)]}
        self.calls = []

    def __call__(self, action, args, receipt):
        self.calls.append(action)
        layer = args.get("layer", "base").lower()
        if action == "create_string":
            if layer in self.layers:
                raise ValueError("layer exists")
            self.layers[layer] = read_native_string(Path(args["path"]))
        if action == "export_string":
            write_native_string(Path(args["path"]), self.layers[layer])
        return {"status": "OK", "layer": layer, "geometry": copy.deepcopy(self.layers[layer])}


class SessionCommandTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.native = NativeFixture()
        self.service = SessionCommands(self.root, "fixture", self.native)

    def tearDown(self):
        self.tmp.cleanup()

    def test_native_function_id_points_to_its_actual_receipt_tool_without_replaying(self):
        record=self.root/'runs/java-controls/fixture/functions/native-fn/command.json'
        record.parent.mkdir(parents=True)
        record.write_text('{"state":"SUBMITTED"}',encoding='utf8')
        original=record.read_bytes()
        with self.assertRaisesRegex(ValueError,'surpac_function_get'):
            self.service.get_command('native-fn')
        self.assertEqual(self.native.calls,[])
        self.assertEqual(record.read_bytes(),original)

    def test_first_native_mesh_inspection_does_not_claim_a_reference_match(self):
        source = self.root / "runs/terrain.dtm"
        source.parent.mkdir(exist_ok=True)
        source.write_bytes(b"DTM fixture read by the doubled native boundary")
        write_native_string(source.with_suffix(".str"), [dict(string_id=1, segment_index=0, point_index=i,
            x=x, y=y, z=0., d1="", d2="", d3="") for i, (x, y) in enumerate(((0., 0.), (1., 0.), (0., 1.)))])
        called = []
        def native(action, args, receipt):
            self.assertEqual(action, "create_mesh")
            called.append(action)
            Path(args["export_path"]).write_text("object_id,trisolation_id,triangle_id,x0,y0,z0,x1,y1,z1,x2,y2,z2\n1,1,1,0,0,0,1,0,0,0,1,0\n", encoding="utf8")
            return dict(status="OK", layer=args["layer"])
        service = SessionCommands(self.root, "mesh", native)
        with self.assertRaisesRegex(ValueError, "fingerprint changed"):
            service.inspect_mesh_copy("bad-sha", source, "0" * 64)
        self.assertEqual(called, [])
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        result = service.inspect_mesh_copy("inspect", source, digest)
        self.assertEqual(result["state"], "SUCCEEDED", result)
        inspected = result["inspection"]
        self.assertTrue(inspected["native_reopen_verified"])
        self.assertFalse(inspected["reference_triangle_match_verified"])
        self.assertFalse(inspected["geological_validity_verified"])
        self.assertEqual(inspected["triangle_count"], 1)
        exported = self.root / inspected["triangles_artifact"]
        self.assertEqual(inspected["triangles_sha256"], hashlib.sha256(exported.read_bytes()).hexdigest())
        self.assertEqual(inspected["surface_area_3d"], .5)
        self.assertEqual(inspected["degenerate_triangles"], 0)
        self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), digest)

    def test_preview_apply_and_repeat_preserve_original_and_attributes(self):
        ref = self.service.object_state("base")
        old = copy.deepcopy(self.native.layers["base"])
        preview = self.service.preview("p1", ref, "extend_open_segment", segment_index=0,
            endpoint="end", direction="east", distance=15.0, coordinate_convention="X_E_Y_N_Z_UP_M")
        self.assertEqual(preview["state"], "SUCCEEDED", preview.get("error"))
        self.assertEqual(self.native.layers["base"], old)
        new = self.native.layers[preview["candidate"]["layer"]]
        self.assertEqual(new[-1]["x"], 35.0)
        self.assertEqual(new[-1]["z"], 30.0)
        self.assertEqual(new[-1]["d1"], "")
        self.assertEqual(new[:-1], old)
        self.service.apply("a1", "p1")
        count = len(self.native.calls)
        self.service.apply("a1", "p1")
        self.assertEqual(len(self.native.calls), count)

    def test_manual_change_blocks_old_preview_and_retains_newer_work(self):
        ref = self.service.object_state("base")
        self.service.preview("p1", ref, "move_point", point_index=1, x=12.0, y=20.0, z=30.0)
        self.native.layers["base"][0]["x"] = 99.0
        with self.assertRaisesRegex(ValueError, "changed|Stale"):
            self.service.apply("a1", "p1")
        self.assertEqual(self.native.layers["base"][0]["x"], 99.0)

    def test_save_reopens_the_exported_file_before_reporting_success(self):
        ref = self.service.object_state("base")
        original = copy.deepcopy(self.native.layers["base"])
        opened_files = []

        def native(action, args, receipt):
            if action == "create_string":
                opened_files.append(Path(args["path"]))
            return self.native(action, args, receipt)

        self.service.invoke = native
        result = self.service.save_copy("save-roundtrip", ref)
        exported = self.root / result["saved"]["exported"]
        self.assertIn(exported, opened_files, "The actual native export must be reopened")
        self.assertTrue(result["native_reopen_verified"])
        self.assertEqual(result["reopened"]["geometry"], result["saved"]["geometry"])
        self.assertNotEqual(result["reopened"]["layer"], result["saved"]["layer"])
        self.assertEqual(self.native.layers["base"], original)
        calls = len(self.native.calls)
        self.assertEqual(self.service.save_copy("save-roundtrip", ref), result)
        self.assertEqual(len(self.native.calls), calls, "A repeated save must not reopen again")

    def test_save_reopen_mismatch_cannot_return_verified(self):
        ref = self.service.object_state("base")

        def native(action, args, receipt):
            result = self.native(action, args, receipt)
            if action == "create_string" and args["path"].endswith("-native.str"):
                self.native.layers[result["layer"]][1]["z"] += 10
            return result

        self.service.invoke = native
        with self.assertRaisesRegex(ValueError, "mismatch|error|Coordinate"):
            self.service.save_copy("save-reopen-mismatch", ref)
        command = self.service.get_command("save-reopen-mismatch")
        self.assertEqual(command["state"], "FAILED")
        self.assertNotIn("native_reopen_verified", command)
        self.assertEqual(self.native.layers["base"][1]["z"], 30.0)

    def test_new_id_cannot_traverse_and_unknown_is_not_replayed(self):
        with self.assertRaises(ValueError):
            self.service.get_command("../other")
        def uncertain(*args):
            raise TimeoutError("Native may have completed")
        service = SessionCommands(self.root, "timeout", uncertain)
        ref = {"session_id": "timeout", "layer": "base", "digest": "not-current"}
        result = service.preview("p1", ref, "move_point", point_index=1, x=1.0, y=2.0, z=3.0)
        self.assertEqual(result["state"], "UNKNOWN_REQUIRES_RECONCILIATION")
        self.assertTrue((self.root / "runs/.native.lock").exists())
        self.assertEqual(service.preview("p1", ref, "move_point", point_index=1,
            x=1.0, y=2.0, z=3.0)["state"], "UNKNOWN_REQUIRES_RECONCILIATION")

    def test_native_value_error_after_side_effect_is_also_unknown(self):
        base = self.service.object_state("base")
        def broken(action, args, receipt):
            result = self.native(action, args, receipt)
            if action == "create_string":
                raise ValueError("reply framing damaged after creation")
            return result
        service = SessionCommands(self.root, "fixture", broken)
        result = service.preview("broken", base, "move_point", point_index=1, x=11, y=20, z=30)
        self.assertEqual(result["state"], "UNKNOWN_REQUIRES_RECONCILIATION")
        self.assertEqual(len(self.native.layers), 2)
        self.assertTrue((self.root / "runs/.native.lock").exists())

    def test_native_export_separator_spaces_are_not_description_data(self):
        exported = self.root / "native.str"
        exported.write_text('Native copy\n0,0,0,0\n1, 2.000, 1.000, 3.000, 解释候选,0001\n'
                            '1, 2.000, 2.000, 3.000, \n0,0,0,0, END\n', encoding="gb18030")
        rows = read_native_string(exported)
        self.assertEqual(rows[0]["d1"], "解释候选")
        self.assertEqual(rows[0]["d2"], "0001")
        self.assertEqual(rows[1]["d1"], "")

    def test_translate_segment_preserves_unrelated_and_updates_coordinates(self):
        self.native.layers["multi"] = [
            dict(string_id=1, segment_index=0, point_index=0, x=0.0, y=0.0, z=0.0, d1="s1s0p0", d2="", d3=""),
            dict(string_id=1, segment_index=0, point_index=1, x=10.0, y=0.0, z=0.0, d1="s1s0p1", d2="", d3=""),
            dict(string_id=1, segment_index=0, point_index=2, x=20.0, y=0.0, z=0.0, d1="s1s0p2", d2="", d3=""),
            dict(string_id=1, segment_index=1, point_index=0, x=0.0, y=10.0, z=0.0, d1="s1s1p0", d2="", d3=""),
            dict(string_id=1, segment_index=1, point_index=1, x=10.0, y=10.0, z=0.0, d1="s1s1p1", d2="", d3=""),
            dict(string_id=2, segment_index=0, point_index=0, x=0.0, y=20.0, z=5.0, d1="s2s0p0", d2="", d3=""),
            dict(string_id=2, segment_index=0, point_index=1, x=10.0, y=20.0, z=5.0, d1="s2s0p1", d2="", d3=""),
        ]
        ref = self.service.object_state("multi")
        preview = self.service.preview(
            "tr1", ref, "translate_segment", string_id=1, segment_index=0,
            dx=5.0, dy=-3.0, dz=2.5, coordinate_convention="LOCAL_METRE_XYZ"
        )
        self.assertEqual(preview["state"], "SUCCEEDED", preview.get("error"))
        candidate = preview["candidate"]["geometry"]
        # Segment (1, 0) translated
        s1s0 = [r for r in candidate if r["string_id"] == 1 and r["segment_index"] == 0]
        self.assertEqual(len(s1s0), 3)
        self.assertAlmostEqual(s1s0[0]["x"], 5.0)
        self.assertAlmostEqual(s1s0[0]["y"], -3.0)
        self.assertAlmostEqual(s1s0[0]["z"], 2.5)
        self.assertEqual(s1s0[0]["d1"], "s1s0p0")
        self.assertAlmostEqual(s1s0[1]["x"], 15.0)
        self.assertAlmostEqual(s1s0[2]["x"], 25.0)
        # Segment (1, 1) and (2, 0) preserved
        s1s1 = [r for r in candidate if r["string_id"] == 1 and r["segment_index"] == 1]
        self.assertEqual(s1s1[0]["y"], 10.0)
        s2s0 = [r for r in candidate if r["string_id"] == 2 and r["segment_index"] == 0]
        self.assertEqual(s2s0[0]["z"], 5.0)

        # Degenerate translation refused
        with self.assertRaisesRegex(ValueError, "Degenerate"):
            self.service.preview(
                "tr_deg", ref, "translate_segment", string_id=1, segment_index=0,
                dx=0.0, dy=0.0, dz=0.0, coordinate_convention="LOCAL_METRE_XYZ"
            )
        # Section constrained refused
        with self.assertRaisesRegex(ValueError, "section constraint"):
            self.service.preview(
                "tr_sec", ref, "translate_segment", string_id=1, segment_index=0,
                dx=1.0, dy=0.0, dz=0.0, coordinate_convention="LOCAL_METRE_XYZ", section_constrained=True
            )
        # Inferred geographic convention refused
        with self.assertRaisesRegex(ValueError, "coordinate convention"):
            self.service.preview(
                "tr_crs", ref, "translate_segment", string_id=1, segment_index=0,
                dx=1.0, dy=0.0, dz=0.0, coordinate_convention="EPSG_4326"
            )

    def test_rotate_segment_axes_and_pivot(self):
        self.native.layers["rot"] = [
            dict(string_id=1, segment_index=0, point_index=0, x=10.0, y=0.0, z=0.0, d1="", d2="", d3=""),
            dict(string_id=1, segment_index=0, point_index=1, x=20.0, y=0.0, z=0.0, d1="", d2="", d3=""),
        ]
        ref = self.service.object_state("rot")

        # Z axis rotation around pivot (10, 0, 0) by 90 degrees
        p_z = self.service.preview(
            "rz", ref, "rotate_segment", string_id=1, segment_index=0,
            axis="Z", angle_degrees=90.0, pivot_x=10.0, pivot_y=0.0, pivot_z=0.0,
            coordinate_convention="LOCAL_METRE_XYZ"
        )
        self.assertEqual(p_z["state"], "SUCCEEDED")
        geom_z = p_z["candidate"]["geometry"]
        self.assertAlmostEqual(geom_z[0]["x"], 10.0)
        self.assertAlmostEqual(geom_z[0]["y"], 0.0)
        self.assertAlmostEqual(geom_z[1]["x"], 10.0)
        self.assertAlmostEqual(geom_z[1]["y"], 10.0)

        # X axis rotation around pivot (0, 10, 0) by 90 degrees
        self.native.layers["rot_x"] = [
            dict(string_id=1, segment_index=0, point_index=0, x=0.0, y=10.0, z=0.0, d1="", d2="", d3=""),
            dict(string_id=1, segment_index=0, point_index=1, x=0.0, y=20.0, z=0.0, d1="", d2="", d3=""),
        ]
        ref_x = self.service.object_state("rot_x")
        p_x = self.service.preview(
            "rx", ref_x, "rotate_segment", string_id=1, segment_index=0,
            axis="X", angle_degrees=90.0, pivot_x=0.0, pivot_y=10.0, pivot_z=0.0,
            coordinate_convention="LOCAL_METRE_XYZ"
        )
        self.assertEqual(p_x["state"], "SUCCEEDED")
        geom_x = p_x["candidate"]["geometry"]
        self.assertAlmostEqual(geom_x[1]["y"], 10.0)
        self.assertAlmostEqual(geom_x[1]["z"], 10.0)

        # Y axis rotation around pivot (0, 0, 10) by 90 degrees
        self.native.layers["rot_y"] = [
            dict(string_id=1, segment_index=0, point_index=0, x=0.0, y=0.0, z=10.0, d1="", d2="", d3=""),
            dict(string_id=1, segment_index=0, point_index=1, x=0.0, y=0.0, z=20.0, d1="", d2="", d3=""),
        ]
        ref_y = self.service.object_state("rot_y")
        p_y = self.service.preview(
            "ry", ref_y, "rotate_segment", string_id=1, segment_index=0,
            axis="Y", angle_degrees=90.0, pivot_x=0.0, pivot_y=0.0, pivot_z=10.0,
            coordinate_convention="LOCAL_METRE_XYZ"
        )
        self.assertEqual(p_y["state"], "SUCCEEDED")
        geom_y = p_y["candidate"]["geometry"]
        self.assertAlmostEqual(geom_y[1]["x"], 10.0)
        self.assertAlmostEqual(geom_y[1]["z"], 10.0)

        # Degenerate angle = 0 refused
        with self.assertRaisesRegex(ValueError, "Degenerate"):
            self.service.preview(
                "r_deg", ref, "rotate_segment", string_id=1, segment_index=0,
                axis="Z", angle_degrees=0.0, pivot_x=0.0, pivot_y=0.0, pivot_z=0.0,
                coordinate_convention="LOCAL_METRE_XYZ"
            )

    def test_reverse_segment_open_and_closed(self):
        # Open segment reversal
        self.native.layers["open_rev"] = [
            dict(string_id=1, segment_index=0, point_index=0, x=0.0, y=0.0, z=0.0, d1="p0", d2="", d3=""),
            dict(string_id=1, segment_index=0, point_index=1, x=10.0, y=0.0, z=0.0, d1="p1", d2="", d3=""),
            dict(string_id=1, segment_index=0, point_index=2, x=20.0, y=0.0, z=0.0, d1="p2", d2="", d3=""),
        ]
        ref_open = self.service.object_state("open_rev")
        p_rev = self.service.preview("rev1", ref_open, "reverse_segment", string_id=1, segment_index=0)
        self.assertEqual(p_rev["state"], "SUCCEEDED")
        geom_rev = p_rev["candidate"]["geometry"]
        self.assertEqual([r["point_index"] for r in geom_rev], [0, 1, 2])
        self.assertEqual([r["d1"] for r in geom_rev], ["p2", "p1", "p0"])
        self.assertAlmostEqual(geom_rev[0]["x"], 20.0)
        self.assertAlmostEqual(geom_rev[2]["x"], 0.0)

        # Closed segment reversal: [A, B, C, D, A] -> [A, D, C, B, A]
        self.native.layers["closed_rev"] = [
            dict(string_id=1, segment_index=0, point_index=0, x=0.0, y=0.0, z=0.0, d1="A", d2="", d3=""),
            dict(string_id=1, segment_index=0, point_index=1, x=10.0, y=0.0, z=0.0, d1="B", d2="", d3=""),
            dict(string_id=1, segment_index=0, point_index=2, x=10.0, y=10.0, z=0.0, d1="C", d2="", d3=""),
            dict(string_id=1, segment_index=0, point_index=3, x=0.0, y=10.0, z=0.0, d1="D", d2="", d3=""),
            dict(string_id=1, segment_index=0, point_index=4, x=0.0, y=0.0, z=0.0, d1="A", d2="", d3=""),
        ]
        ref_closed = self.service.object_state("closed_rev")
        p_closed_rev = self.service.preview("rev2", ref_closed, "reverse_segment", string_id=1, segment_index=0)
        self.assertEqual(p_closed_rev["state"], "SUCCEEDED")
        geom_cr = p_closed_rev["candidate"]["geometry"]
        self.assertEqual([r["point_index"] for r in geom_cr], [0, 1, 2, 3, 4])
        self.assertEqual([r["d1"] for r in geom_cr], ["A", "D", "C", "B", "A"])
        # Closure verified
        self.assertEqual(geom_cr[0]["x"], geom_cr[-1]["x"])
        self.assertEqual(geom_cr[0]["y"], geom_cr[-1]["y"])

        # 1-point segment reversal refused
        self.native.layers["single"] = [
            dict(string_id=1, segment_index=0, point_index=0, x=0.0, y=0.0, z=0.0, d1="", d2="", d3="")
        ]
        ref_single = self.service.object_state("single")
        with self.assertRaisesRegex(ValueError, "insufficient vertices"):
            self.service.preview("rev_bad", ref_single, "reverse_segment", string_id=1, segment_index=0)

    def test_insert_point_interior_and_closed_endpoint_refusal(self):
        self.native.layers["ins_open"] = [
            dict(string_id=1, segment_index=0, point_index=0, x=0.0, y=0.0, z=0.0, d1="p0", d2="", d3=""),
            dict(string_id=1, segment_index=0, point_index=1, x=10.0, y=0.0, z=0.0, d1="p1", d2="", d3=""),
            dict(string_id=1, segment_index=0, point_index=2, x=20.0, y=0.0, z=0.0, d1="p2", d2="", d3=""),
        ]
        ref_open = self.service.object_state("ins_open")
        p_ins = self.service.preview(
            "ins1", ref_open, "insert_point", string_id=1, segment_index=0,
            point_index=1, position="after", x=15.0, y=0.0, z=0.0, d1="inserted"
        )
        self.assertEqual(p_ins["state"], "SUCCEEDED")
        geom_ins = p_ins["candidate"]["geometry"]
        self.assertEqual(len(geom_ins), 4)
        self.assertEqual([r["point_index"] for r in geom_ins], [0, 1, 2, 3])
        self.assertEqual(geom_ins[2]["d1"], "inserted")
        self.assertEqual(geom_ins[2]["d2"], "")
        self.assertAlmostEqual(geom_ins[2]["x"], 15.0)

        # Closed segment: interior insertion succeeds
        self.native.layers["ins_closed"] = [
            dict(string_id=1, segment_index=0, point_index=0, x=0.0, y=0.0, z=0.0, d1="A", d2="", d3=""),
            dict(string_id=1, segment_index=0, point_index=1, x=10.0, y=0.0, z=0.0, d1="B", d2="", d3=""),
            dict(string_id=1, segment_index=0, point_index=2, x=10.0, y=10.0, z=0.0, d1="C", d2="", d3=""),
            dict(string_id=1, segment_index=0, point_index=3, x=0.0, y=10.0, z=0.0, d1="D", d2="", d3=""),
            dict(string_id=1, segment_index=0, point_index=4, x=0.0, y=0.0, z=0.0, d1="A", d2="", d3=""),
        ]
        ref_closed = self.service.object_state("ins_closed")
        p_cins = self.service.preview(
            "ins_c_ok", ref_closed, "insert_point", string_id=1, segment_index=0,
            point_index=1, position="after", x=10.0, y=5.0, z=0.0, d1="mid"
        )
        self.assertEqual(p_cins["state"], "SUCCEEDED")
        self.assertEqual(len(p_cins["candidate"]["geometry"]), 6)
        self.assertEqual(p_cins["candidate"]["geometry"][0]["x"], p_cins["candidate"]["geometry"][-1]["x"])

        # Closed segment: insertion outside closure refused
        with self.assertRaisesRegex(ValueError, "closed segment boundary"):
            self.service.preview(
                "ins_c_bad0", ref_closed, "insert_point", string_id=1, segment_index=0,
                point_index=0, position="before", x=-5.0, y=0.0, z=0.0
            )
        with self.assertRaisesRegex(ValueError, "closed segment boundary"):
            self.service.preview(
                "ins_c_badend", ref_closed, "insert_point", string_id=1, segment_index=0,
                point_index=4, position="after", x=-5.0, y=0.0, z=0.0
            )

    def test_remove_point_interior_and_closed_endpoint_refusal(self):
        self.native.layers["rem_open"] = [
            dict(string_id=1, segment_index=0, point_index=0, x=0.0, y=0.0, z=0.0, d1="", d2="", d3=""),
            dict(string_id=1, segment_index=0, point_index=1, x=10.0, y=0.0, z=0.0, d1="", d2="", d3=""),
            dict(string_id=1, segment_index=0, point_index=2, x=20.0, y=0.0, z=0.0, d1="", d2="", d3=""),
        ]
        ref_open = self.service.object_state("rem_open")
        p_rem = self.service.preview("rem1", ref_open, "remove_point", string_id=1, segment_index=0, point_index=1)
        self.assertEqual(p_rem["state"], "SUCCEEDED")
        geom_rem = p_rem["candidate"]["geometry"]
        self.assertEqual(len(geom_rem), 2)
        self.assertEqual([r["point_index"] for r in geom_rem], [0, 1])
        self.assertAlmostEqual(geom_rem[1]["x"], 20.0)

        # Removing below min vertices in open segment refused
        with self.assertRaisesRegex(ValueError, "at least 2 vertices"):
            self.service.preview("rem_too_few", p_rem["candidate"], "remove_point", string_id=1, segment_index=0, point_index=0)

        # Closed segment: 5 points (4 vertices + closure)
        self.native.layers["rem_closed"] = [
            dict(string_id=1, segment_index=0, point_index=0, x=0.0, y=0.0, z=0.0, d1="A", d2="", d3=""),
            dict(string_id=1, segment_index=0, point_index=1, x=10.0, y=0.0, z=0.0, d1="B", d2="", d3=""),
            dict(string_id=1, segment_index=0, point_index=2, x=10.0, y=10.0, z=0.0, d1="C", d2="", d3=""),
            dict(string_id=1, segment_index=0, point_index=3, x=0.0, y=10.0, z=0.0, d1="D", d2="", d3=""),
            dict(string_id=1, segment_index=0, point_index=4, x=0.0, y=0.0, z=0.0, d1="A", d2="", d3=""),
        ]
        ref_closed = self.service.object_state("rem_closed")
        # Interior removal succeeds
        p_crem = self.service.preview("rem_c_ok", ref_closed, "remove_point", string_id=1, segment_index=0, point_index=2)
        self.assertEqual(p_crem["state"], "SUCCEEDED")
        self.assertEqual(len(p_crem["candidate"]["geometry"]), 4)
        self.assertEqual(p_crem["candidate"]["geometry"][0]["x"], p_crem["candidate"]["geometry"][-1]["x"])

        # Removing closing endpoint refused
        with self.assertRaisesRegex(ValueError, "closing endpoint"):
            self.service.preview("rem_c_bad0", ref_closed, "remove_point", string_id=1, segment_index=0, point_index=0)
        with self.assertRaisesRegex(ValueError, "closing endpoint"):
            self.service.preview("rem_c_badend", ref_closed, "remove_point", string_id=1, segment_index=0, point_index=4)

        # Removing from 4-point closed segment refused (would leave < 3 distinct vertices)
        with self.assertRaisesRegex(ValueError, "at least 3 distinct vertices"):
            self.service.preview("rem_c_min", p_crem["candidate"], "remove_point", string_id=1, segment_index=0, point_index=1)

    def test_build_drawing_rows_and_label_validation(self):
        polylines = [
            {
                "string_id": 1,
                "segment_index": 0,
                "points": [[0.0, 0.0, 0.0], [10.0, 0.0, 0.0], [10.0, 10.0, 0.0]],
                "closed": True,
                "d1": "bench_outline"
            }
        ]
        points = [
            {
                "string_id": 2,
                "segment_index": 0,
                "x": 5.0,
                "y": 5.0,
                "z": 1.0,
                "d1": "survey_pin"
            }
        ]
        rows = build_drawing_rows(polylines=polylines, points=points, geometry_label="USER_SUPPLIED_GEOMETRY")
        self.assertEqual(len(rows), 5)  # 4 for closed polyline (auto-closed) + 1 point
        self.assertEqual(rows[0]["string_id"], 1)
        self.assertEqual(rows[3]["x"], rows[0]["x"])
        self.assertEqual(rows[3]["y"], rows[0]["y"])
        self.assertEqual(rows[4]["string_id"], 2)
        self.assertEqual(rows[4]["d1"], "survey_pin")

        # Geological labels rejected
        with self.assertRaisesRegex(ValueError, "labelled USER_SUPPLIED_GEOMETRY or SYNTHETIC"):
            build_drawing_rows(points=points, geometry_label="MEASURED_ASSAYS")

        # Empty input rejected
        with self.assertRaisesRegex(ValueError, "No geometry supplied"):
            build_drawing_rows(geometry_label="USER_SUPPLIED_GEOMETRY")


if __name__ == "__main__":
    unittest.main()
