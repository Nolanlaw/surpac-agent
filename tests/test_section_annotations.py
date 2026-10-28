"""Unit tests for source-bound section annotations helper module.

Verifies:
- Trajectory check point interpolation along piecewise-linear segments
- Collar and top visible point labels with corridor filtering (in-band vs off-section)
- Polyline labeling honesty (labeled 'native_check_point_polyline', never exact curved hole)
- Nonuniform intervals and disjoint unlogged gaps (gaps NOT filled)
- Censored assay values (<dl, <0.01) and missing values (-1.0)
- Unstated element units preserved as 'source_unit (unstated)' without inventing % or g/t
- Explicit unavailable handling for absent lithology, density, QAQC, and UNKNOWN CRS
- Grounded Surpac SCL draw syntax citations and native text stage declaration
- Generation of valid native Surpac string rows (strings 3, 4, 5) with D-fields
"""
from __future__ import annotations

import csv
import json
from pathlib import Path
import tempfile
import unittest

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from surpac_bridge.section_annotations import (
    frame,
    project_point,
    interpolate_trajectory_point,
    subdivide_interval_along_trajectory,
    clip_segment_to_section,
    extract_hole_labels,
    extract_lithology_intervals,
    extract_assay_intervals,
    build_section_annotation_manifest,
    build_annotation_str_rows,
    build_plot_annotations,
    OFFICIAL_SCL_DRAW_CITATION,
    OFFICIAL_AUTOPLOT_CITATION,
)


class TestSectionAnnotations(unittest.TestCase):
    """Test suite for section annotations extraction and honest metadata generation."""

    def setUp(self):
        self.start = [100.0, 200.0]
        self.end = [300.0, 200.0]  # East-West line of length 200m
        self.half_width = 15.0      # corridor from y=185 to y=215

    def test_frame_and_point_projection(self):
        u, n, length = frame(self.start, self.end)
        self.assertAlmostEqual(length, 200.0)
        self.assertAlmostEqual(u[0], 1.0)
        self.assertAlmostEqual(u[1], 0.0)
        self.assertAlmostEqual(n[0], 0.0)
        self.assertAlmostEqual(n[1], 1.0)

        # Point on section line at x=150, y=200, z=50
        s, lat, z = project_point(150.0, 200.0, 50.0, self.start, u, n)
        self.assertAlmostEqual(s, 50.0)
        self.assertAlmostEqual(lat, 0.0)
        self.assertAlmostEqual(z, 50.0)

        # Point offset laterally by +10m
        s, lat, z = project_point(150.0, 210.0, 50.0, self.start, u, n)
        self.assertAlmostEqual(s, 50.0)
        self.assertAlmostEqual(lat, 10.0)

    def test_plot_columns_preserve_every_interval_in_native_string_order(self):
        assay = [dict(hole_id='H', d1='H', d2='cu:'+str(i), d3=str(i),
                      status=status, unit='source_unit', source_row=i+2, raw_value=str(i),
                      projected_points=[[25, 40-i*5, 0], [25, 38-i*5, 0]])
                 for i, status in enumerate(['missing', 'exact', 'censored_below_detection_limit'])]
        manifest = dict(hole_labels=[], assay=dict(intervals=assay, element='cu', unit='source_unit'),
                        lithology=dict(intervals=[], status='UNAVAILABLE'), frame=dict(length_m=100),
                        crs=dict(status='UNKNOWN'), density=dict(status='UNAVAILABLE'), qaqc=dict(status='UNAVAILABLE'))
        rows = build_plot_annotations(manifest, [dict(y=0), dict(y=50)])
        self.assertEqual([r['string_id'] for r in rows], sorted(r['string_id'] for r in rows))
        columns = [r for r in rows if r['string_id'] in (4, 10, 11)]
        self.assertEqual(len(columns), 6)
        self.assertEqual({r['d6'] for r in columns}, {'2', '3', '4'})
        self.assertEqual({r['d5'] for r in columns}, {a['status'] for a in assay})
        self.assertTrue(all(r['x'] > 25 for r in columns), 'Display column offset must be explicit')
        self.assertTrue(all(p[0] == 25 for a in assay for p in a['projected_points']), 'Source geometry cannot move')
        from surpac_bridge.session_commands import write_native_string, read_native_string, verify_geometry
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'columns.str'
            write_native_string(path, rows)
            self.assertEqual(verify_geometry(rows, read_native_string(path))['max_xyz_error_project_units'], 0)

    def test_trajectory_interpolation_piecewise_linear(self):
        # Trajectory check points: depth 0 at (100, 200, 50), depth 100 at (100, 200, -50)
        pts = [
            [0.0, 100.0, 200.0, 50.0],
            [50.0, 110.0, 200.0, 0.0],
            [100.0, 120.0, 200.0, -50.0],
        ]
        # At depth 25 (halfway between 0 and 50)
        p25 = interpolate_trajectory_point(pts, 25.0)
        self.assertAlmostEqual(p25[0], 105.0)
        self.assertAlmostEqual(p25[1], 200.0)
        self.assertAlmostEqual(p25[2], 25.0)

        # Strictly reject depths outside observed support: no silent clamping or extrapolation
        with self.assertRaisesRegex(ValueError, "outside observed trajectory support"):
            interpolate_trajectory_point(pts, -10.0)
        with self.assertRaisesRegex(ValueError, "outside observed trajectory support"):
            interpolate_trajectory_point(pts, 150.0)

    def test_out_of_support_intervals_clipped_or_rejected_with_remainders(self):
        pts = [
            [0.0, 100.0, 200.0, 50.0],
            [50.0, 100.0, 200.0, 0.0],
            [100.0, 100.0, 200.0, -50.0],
        ]
        # 1. Fully supported interval [10, 40]
        segs, disp, rem = subdivide_interval_along_trajectory(pts, 10.0, 40.0)
        self.assertEqual(disp, (10.0, 40.0))
        self.assertEqual(rem, [])
        self.assertEqual(len(segs), 1)

        # 2. Partially supported interval extending beyond TD [80, 120] -> clips to [80, 100], rem=[(100, 120)]
        segs, disp, rem = subdivide_interval_along_trajectory(pts, 80.0, 120.0)
        self.assertEqual(disp, (80.0, 100.0))
        self.assertEqual(rem, [(100.0, 120.0)])
        self.assertEqual(len(segs), 1)
        self.assertAlmostEqual(segs[0][1][2], -50.0)

        # 3. Partially supported interval starting before collar [-15, 25] -> clips to [0, 25], rem=[(-15, 0)]
        segs, disp, rem = subdivide_interval_along_trajectory(pts, -15.0, 25.0)
        self.assertEqual(disp, (0.0, 25.0))
        self.assertEqual(rem, [(-15.0, 0.0)])
        self.assertEqual(len(segs), 1)
        self.assertAlmostEqual(segs[0][0][2], 50.0)

        # 4. Completely unsupported interval beyond TD [110, 140] -> rejected, disp=None, rem=[(110, 140)]
        segs, disp, rem = subdivide_interval_along_trajectory(pts, 110.0, 140.0)
        self.assertIsNone(disp)
        self.assertEqual(rem, [(110.0, 140.0)])
        self.assertEqual(segs, [])

        # 5. Completely unsupported interval before collar [-50, -10] -> rejected, disp=None, rem=[(-50, -10)]
        segs, disp, rem = subdivide_interval_along_trajectory(pts, -50.0, -10.0)
        self.assertIsNone(disp)
        self.assertEqual(rem, [(-50.0, -10.0)])
        self.assertEqual(segs, [])

    def test_hole_labels_corridor_filtering_and_honest_polyline_label(self):
        tracks = {
            # H1: In-band, collar at (150, 200, 50), vertical
            "H1": [
                [0.0, 150.0, 200.0, 50.0],
                [50.0, 150.0, 200.0, 0.0],
            ],
            # H2: In-band inclined, collar at (180, 210, 45) -> lat = +10m <= 15m
            "H2": [
                [0.0, 180.0, 210.0, 45.0],
                [60.0, 185.0, 212.0, -10.0],
            ],
            # H3: Off-section, collar at (150, 250, 50) -> lat = +50m > 15m
            "H3": [
                [0.0, 150.0, 250.0, 50.0],
                [50.0, 150.0, 250.0, 0.0],
            ],
        }
        labels = extract_hole_labels(tracks, self.start, self.end, self.half_width)
        label_ids = [lbl["hole_id"] for lbl in labels]

        self.assertIn("H1", label_ids)
        self.assertIn("H2", label_ids)
        self.assertNotIn("H3", label_ids, "Off-section hole H3 must not be labeled on section")

        h1_lbl = next(l for l in labels if l["hole_id"] == "H1")
        self.assertEqual(h1_lbl["trace_type"], "native_check_point_polyline")
        self.assertNotEqual(h1_lbl["trace_type"], "curved_hole", "Must never fabricate exact curved hole claim")
        self.assertAlmostEqual(h1_lbl["projected_coord"][0], 50.0)
        self.assertAlmostEqual(h1_lbl["projected_coord"][1], 50.0)
        self.assertAlmostEqual(h1_lbl["lateral_offset_m"], 0.0)
        self.assertEqual(h1_lbl["d1"], "H1")
        self.assertEqual(h1_lbl["d2"], "COLLAR_LABEL")

        h2_lbl = next(l for l in labels if l["hole_id"] == "H2")
        self.assertAlmostEqual(h2_lbl["lateral_offset_m"], 10.0)

    def test_nonuniform_intervals_and_disjoint_gaps_lithology(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            # Trajectory for hole H1
            tracks = {
                "H1": [
                    [0.0, 150.0, 200.0, 50.0],
                    [50.0, 150.0, 200.0, 0.0],
                    [100.0, 150.0, 200.0, -50.0],
                ]
            }
            # Nonuniform intervals and disjoint gaps:
            # 0.0 - 12.5: BASALT (length 12.5m)
            # [12.5 - 20.0: GAP / UNLOGGED - no record!]
            # 20.0 - 25.3: GABBRO (length 5.3m)
            # 25.3 - 60.0: GRANITE (crosses check point at 50m)
            lith_csv = root / "native_lithology.csv"
            lith_csv.write_text(
                "hole_id,from,to,lithology\n"
                "H1,0.0,12.5,BASALT\n"
                "H1,20.0,25.3,GABBRO\n"
                "H1,25.3,60.0,GRANITE\n",
                encoding="utf8",
            )
            result = extract_lithology_intervals(root, tracks, self.start, self.end, self.half_width)
            self.assertEqual(result["status"], "PRESENT")
            self.assertEqual(result["intervals_count"], 4)  # 25.3-60 is split by check point at 50m

            # Verify gap is preserved: no interval covers 12.5 - 20.0
            for iv in result["intervals"]:
                self.assertFalse(13.0 <= iv["depth_from"] < 19.0)
                self.assertFalse(13.0 < iv["depth_to"] <= 19.0)

            basalt = result["intervals"][0]
            self.assertEqual(basalt["lithology"], "BASALT")
            self.assertAlmostEqual(basalt["depth_from"], 0.0)
            self.assertAlmostEqual(basalt["depth_to"], 12.5)
            self.assertEqual(basalt["d2"], "BASALT")
            self.assertEqual(basalt["d3"], "0.00-12.50")

    def test_missing_lithology_explicitly_unavailable_never_infer_from_grades(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            tracks = {"H1": [[0.0, 150.0, 200.0, 50.0], [50.0, 150.0, 200.0, 0.0]]}
            # No native_lithology.csv in directory
            plan = {"summary": {"lithology_present": False}}
            result = extract_lithology_intervals(root, tracks, self.start, self.end, self.half_width, plan=plan)
            self.assertEqual(result["status"], "UNAVAILABLE")
            self.assertFalse(result["table_present"])
            self.assertIn("geology cannot be inferred from grades", result["reason"])
            self.assertEqual(result["intervals"], [])

    def test_censored_assay_values_and_unstated_units(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            tracks = {
                "H1": [
                    [0.0, 150.0, 200.0, 50.0],
                    [100.0, 150.0, 200.0, -50.0],
                ]
            }
            # Assay with exact, censored (<0.01), and missing (-1.0) values
            assay_csv = root / "native_assay.csv"
            assay_csv.write_text(
                "hole_id,depth_from,depth_to,cu,raw_cu,flag_cu\n"
                "H1,0.0,10.0,0.45,0.45,exact\n"
                "H1,10.0,20.0,-1.0,<0.01,<dl\n"
                "H1,20.0,30.0,-1.0,,missing\n",
                encoding="utf8",
            )
            plan = {
                "summary": {
                    "element_units": {"cu": "source_unit"},
                }
            }
            result = extract_assay_intervals(root, tracks, self.start, self.end, self.half_width, plan=plan, element="cu")
            self.assertEqual(result["status"], "PRESENT")
            self.assertEqual(result["unit"], "source_unit (unstated in source)")
            self.assertNotEqual(result["unit"], "%", "Must never assume percentage for unstated unit")

            self.assertEqual(result["censored_count"], 1)
            self.assertEqual(result["missing_count"], 1)
            self.assertEqual(result["intervals_count"], 3)

            # Interval 0: exact
            iv0 = result["intervals"][0]
            self.assertEqual(iv0["status"], "exact")
            self.assertAlmostEqual(iv0["value"], 0.45)
            self.assertEqual(iv0["d2"], "cu:0.45")

            # Interval 1: censored below detection limit
            iv1 = result["intervals"][1]
            self.assertEqual(iv1["status"], "censored_below_detection_limit")
            self.assertEqual(iv1["raw_value"], "<0.01")
            self.assertEqual(iv1["d2"], "cu:<0.01")
            self.assertIsNone(iv1["value"], "A detection limit is not an observed concentration")
            self.assertAlmostEqual(iv1["detection_limit"], 0.01)

            # Interval 2: missing
            iv2 = result["intervals"][2]
            self.assertEqual(iv2["status"], "missing")
            self.assertEqual(iv2["d2"], "cu:missing")
            self.assertIsNone(iv2["value"], "The native missing sentinel must not become an observation")
            self.assertEqual(iv2["raw_value"], "", "An explicitly empty source field must not become the native -1 sentinel")

    def test_unsupported_assay_remainder_is_not_silently_discarded(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "native_assay.csv").write_text(
                "hole_id,depth_from,depth_to,cu,flag_cu\n"
                "H,80,120,0.2,exact\nH,130,140,0.3,exact\n", encoding="utf8")
            tracks = {"H": [[0, 150, 200, 50], [100, 150, 200, -50]]}
            result = extract_assay_intervals(root, tracks, self.start, self.end, 15, element="cu")
            self.assertEqual(result["intervals"][0]["displayed_depth_to"], 100)
            self.assertEqual(result["intervals"][0]["unrendered_remainders"], [[100, 120]])
            self.assertEqual(result["unrendered_intervals"][0]["depth_from"], 130)
            self.assertEqual(result["unrendered_intervals"][0]["depth_to"], 140)
            self.assertEqual(result["unrendered_intervals"][0]["source_row"], 3)

    def test_section_uses_the_model_element_and_never_draws_missing_sentinel_as_detection_limit(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / 'native_assay.csv').write_text(
                'hole_id,depth_from,depth_to,cu,ni,raw_ni,flag_ni\n'
                'H,0,10,0.9,0.2,0.2,exact\nH,10,20,0.8,-1.0,,<dl\n', encoding='utf8')
            tracks = {'H': [[0, 150, 200, 50], [30, 150, 200, 20]]}
            plan = dict(request=dict(element='ni'), summary=dict(element_units={'cu':'%', 'ni':'%'}))
            result = extract_assay_intervals(root, tracks, self.start, self.end, 15, plan=plan)
            self.assertEqual(result['element'], 'ni')
            self.assertEqual(result['intervals'][0]['value'], 0.2)
            second = result['intervals'][1]
            self.assertIsNone(second['value'])
            self.assertIsNone(second['detection_limit'])
            self.assertNotIn('-1', second['d2'])
            self.assertIn('unstated', second['d2'])

    def test_displayed_depth_bounds_follow_each_clipped_piece_not_whole_source_interval(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / 'native_assay.csv').write_text('hole_id,depth_from,depth_to,cu\nH,0,30,0.2\n', encoding='utf8')
            tracks = {'H': [[0,0,0,100], [10,10,0,90], [30,30,0,70]]}
            result = extract_assay_intervals(root, tracks, [5,0], [25,0], 1, element='cu')
            parts = result['intervals']
            self.assertEqual([(p['depth_from'], p['depth_to']) for p in parts], [(0,30), (0,30)])
            self.assertEqual([(p['displayed_depth_from'], p['displayed_depth_to']) for p in parts], [(5,10), (10,25)])
            self.assertEqual([p['d3'] for p in parts], ['5.00-10.00', '10.00-25.00'])

    def test_top_observation_is_not_invented_as_collar_and_upper_censoring_is_retained(self):
        tracks = {'H': [[20,150,200,50], [40,150,200,30]]}
        label = extract_hole_labels(tracks,self.start,self.end,15)[0]
        self.assertIsNone(label['collar_xyz'])
        self.assertEqual(label['source_top_check_depth_m'],20)
        self.assertEqual(label['d2'],'FIRST_OBSERVED_CHECKPOINT_LABEL')
        with tempfile.TemporaryDirectory() as tmpdir:
            root=Path(tmpdir)
            (root/'native_assay.csv').write_text('hole_id,depth_from,depth_to,cu,raw_cu,flag_cu\nH,20,30,-1,>10,>ul\n',encoding='utf8')
            result=extract_assay_intervals(root,tracks,self.start,self.end,15,element='cu')['intervals'][0]
            self.assertEqual(result['status'],'censored_above_reporting_limit')
            self.assertIsNone(result['value'])
            self.assertEqual(result['detection_limit'],10)
            self.assertEqual(result['d2'],'cu:>10')

    def test_complete_annotation_manifest_structure_and_citations(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            tracks = {
                "H1": [
                    [0.0, 150.0, 200.0, 50.0],
                    [50.0, 150.0, 200.0, 0.0],
                ]
            }
            params = {
                "section_id": "SEC_TEST_01",
                "run_id": "RUN_SYNTH_01",
                "start_xy_m": self.start,
                "end_xy_m": self.end,
                "half_width_m": self.half_width,
            }
            plan = {
                "summary": {
                    "lithology_present": False,
                    "density": "NOT_PROVIDED_NOT_ESTIMATED",
                    "coordinate_conventions": {"crs": "UNKNOWN"},
                }
            }
            manifest = build_section_annotation_manifest(
                params, root, tracks, self.start, self.end, self.half_width, plan=plan
            )
            self.assertEqual(manifest["schema"], "section-annotations/v1")
            self.assertEqual(manifest["section_id"], "SEC_TEST_01")
            self.assertEqual(manifest["lithology"]["status"], "UNAVAILABLE")
            self.assertEqual(manifest["density"]["status"], "UNAVAILABLE")
            self.assertEqual(manifest["qaqc"]["status"], "UNAVAILABLE")
            self.assertEqual(manifest["crs"]["status"], "UNKNOWN")

            # Native text stage citations
            stage = manifest["native_text_stage"]
            self.assertFalse(stage["rendered"])
            self.assertEqual(stage["stage"], "PREPARED_PENDING_NATIVE_PLOT")
            self.assertIn("draw.htm", stage["official_help_citation"]["document_id"])
            self.assertEqual(
                stage["official_help_citation"]["source_sha256"],
                "37b17c433e9a1d393ece869db0fe97f47ad3f9f0bf2d1c5dd3b7a9676dabf647",
            )
            self.assertIn("Autoplot.htm", stage["autoplot_citation"]["document_id"])

    def test_build_annotation_str_rows(self):
        hole_labels = [{
            "projected_coord": [50.0, 50.0, 0.0],
            "d1": "H1",
            "d2": "COLLAR_LABEL",
            "d3": "lateral=0.00m",
        }]
        assay_intervals = [{
            "projected_points": [[50.0, 50.0, 0.0], [50.0, 40.0, 0.0]],
            "d1": "H1",
            "d2": "cu:0.45",
            "d3": "0.00-10.00",
        }]
        lith_intervals = [{
            "projected_points": [[50.0, 50.0, 0.0], [50.0, 35.0, 0.0]],
            "d1": "H1",
            "d2": "BASALT",
            "d3": "0.00-15.00",
        }]
        rows = build_annotation_str_rows(hole_labels, lith_intervals, assay_intervals)
        self.assertEqual(len(rows), 5)  # 1 collar + 2 assay pts + 2 lith pts

        # String 3: Collar
        str3 = [r for r in rows if r["string_id"] == 3]
        self.assertEqual(len(str3), 1)
        self.assertEqual(str3[0]["d1"], "H1")
        self.assertEqual(str3[0]["d2"], "COLLAR_LABEL")

        # String 4: Assay
        str4 = [r for r in rows if r["string_id"] == 4]
        self.assertEqual(len(str4), 2)
        self.assertEqual(str4[0]["d2"], "cu:0.45")

        # String 5: Lithology
        str5 = [r for r in rows if r["string_id"] == 5]
        self.assertEqual(len(str5), 2)
        self.assertEqual(str5[0]["d2"], "BASALT")


if __name__ == "__main__":
    unittest.main()
