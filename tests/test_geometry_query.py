"""Comprehensive unit test suite for geometry_query module.

Tests cover:
- Analytic 3-4-5 distance calculation
- Nearest segment interior projection and endpoint clamping
- Duplicate native point addresses and degenerate point/segment handling
- Multi-string local vs flat index separation
- Pagination and expect_count pre-pagination mismatch assertions
- Descriptions literal matching and explicit ANY-vertex semantics
- Nonfinite coordinates and strict boolean-as-number rejection
- No-mutation guarantees for input collections and filter dictionaries
- Zero string_id, zero segment_index, and empty descriptions preservation
- Segment closure, counts, endpoints, and 3D bounding box overlaps
"""

import copy
import math
import unittest
from pathlib import Path

import sys
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from surpac_bridge.geometry_query import query_geometry


class TestAnalyticDistance(unittest.TestCase):
    """Verify exact analytic 3-4-5 distances in 3D coordinate space."""

    def test_point_analytic_3_4_5(self):
        rows = [
            {"string_id": 1, "segment_index": 0, "point_index": 0, "x": 0.0, "y": 0.0, "z": 0.0},
            {"string_id": 1, "segment_index": 0, "point_index": 1, "x": 10.0, "y": 0.0, "z": 0.0},
            {"string_id": 2, "segment_index": 0, "point_index": 0, "x": 0.0, "y": 3.0, "z": 4.0},
        ]
        # Distance from (0, 0, 0) to (0, 3, 4) is sqrt(0^2 + 3^2 + 4^2) = 5.0
        res = query_geometry(rows, kind="point", near={"position": [0.0, 0.0, 0.0], "radius": 5.0})
        self.assertEqual(res["matched_count"], 2)
        # Order: distance ascending (0.0 then 5.0)
        self.assertAlmostEqual(res["items"][0]["distance"], 0.0, places=9)
        self.assertEqual(res["items"][0]["flat_index"], 0)
        self.assertAlmostEqual(res["items"][1]["distance"], 5.0, places=9)
        self.assertEqual(res["items"][1]["flat_index"], 2)

        # Exact radius boundary: 4.99 matches only origin
        res_strict = query_geometry(rows, kind="point", near={"position": [0.0, 0.0, 0.0], "radius": 4.99})
        self.assertEqual(res_strict["matched_count"], 1)
        self.assertEqual(res_strict["items"][0]["flat_index"], 0)

    def test_zero_radius_exact_hit(self):
        rows = [
            {"string_id": 1, "segment_index": 0, "point_index": 0, "x": 1.0, "y": 2.0, "z": 3.0},
            {"string_id": 1, "segment_index": 0, "point_index": 1, "x": 1.0, "y": 2.0, "z": 3.0001},
        ]
        res = query_geometry(rows, kind="point", near={"position": [1.0, 2.0, 3.0], "radius": 0.0})
        self.assertEqual(res["matched_count"], 1)
        self.assertAlmostEqual(res["items"][0]["distance"], 0.0, places=9)
        self.assertEqual(res["items"][0]["point_index"], 0)

    def test_permutations_3_4_5(self):
        # Test 3-4-5 across various coordinate axes
        rows = [
            {"string_id": 1, "segment_index": 0, "point_index": 0, "x": 3.0, "y": 4.0, "z": 0.0},
            {"string_id": 1, "segment_index": 0, "point_index": 1, "x": 0.0, "y": 3.0, "z": 4.0},
            {"string_id": 1, "segment_index": 0, "point_index": 2, "x": 4.0, "y": 0.0, "z": 3.0},
        ]
        res = query_geometry(rows, kind="point", near={"position": [0.0, 0.0, 0.0], "radius": 5.0001})
        self.assertEqual(res["matched_count"], 3)
        for item in res["items"]:
            self.assertAlmostEqual(item["distance"], 5.0, places=9)


class TestSegmentInterior(unittest.TestCase):
    """Verify true 3D point-to-polyline distance projecting onto segment interiors and endpoints."""

    def setUp(self):
        # Segment along X axis from (0, 0, 0) to (10, 0, 0)
        self.rows = [
            {"string_id": 1, "segment_index": 0, "point_index": 0, "x": 0.0, "y": 0.0, "z": 0.0},
            {"string_id": 1, "segment_index": 0, "point_index": 1, "x": 10.0, "y": 0.0, "z": 0.0},
        ]

    def test_nearest_segment_interior_projection(self):
        # Query point at (5, 3, 4). Projection is (5, 0, 0), exactly at t = 0.5 (interior).
        # Distance is sqrt((5-5)^2 + (3-0)^2 + (4-0)^2) = 5.0
        res = query_geometry(self.rows, kind="segment", near={"position": [5.0, 3.0, 4.0], "radius": 5.0})
        self.assertEqual(res["matched_count"], 1)
        self.assertAlmostEqual(res["items"][0]["distance"], 5.0, places=9)

        # Radius slightly under 5.0 should not match
        res_miss = query_geometry(self.rows, kind="segment", near={"position": [5.0, 3.0, 4.0], "radius": 4.99})
        self.assertEqual(res_miss["matched_count"], 0)

    def test_nearest_segment_endpoint_clamping_start(self):
        # Query point at (-2, 3, 4). Clamps to start endpoint (0, 0, 0).
        # Distance is sqrt((-2)^2 + 3^2 + 4^2) = sqrt(29) ≈ 5.3851648
        expected_dist = math.sqrt((-2.0) ** 2 + 3.0 ** 2 + 4.0 ** 2)
        res = query_geometry(self.rows, kind="segment", near={"position": [-2.0, 3.0, 4.0], "radius": 6.0})
        self.assertEqual(res["matched_count"], 1)
        self.assertAlmostEqual(res["items"][0]["distance"], expected_dist, places=7)

    def test_nearest_segment_endpoint_clamping_end(self):
        # Query point at (12, 3, 4). Clamps to end endpoint (10, 0, 0).
        # Distance is sqrt((12-10)^2 + 3^2 + 4^2) = sqrt(29) ≈ 5.3851648
        expected_dist = math.sqrt((2.0) ** 2 + 3.0 ** 2 + 4.0 ** 2)
        res = query_geometry(self.rows, kind="segment", near={"position": [12.0, 3.0, 4.0], "radius": 6.0})
        self.assertEqual(res["matched_count"], 1)
        self.assertAlmostEqual(res["items"][0]["distance"], expected_dist, places=7)

    def test_multi_segment_polyline_interior(self):
        # Polyline with two segments: (0,0,0) -> (10,0,0) -> (10,10,0)
        rows = [
            {"string_id": 1, "segment_index": 0, "point_index": 0, "x": 0.0, "y": 0.0, "z": 0.0},
            {"string_id": 1, "segment_index": 0, "point_index": 1, "x": 10.0, "y": 0.0, "z": 0.0},
            {"string_id": 1, "segment_index": 0, "point_index": 2, "x": 10.0, "y": 10.0, "z": 0.0},
        ]
        # Query point near second segment: (13, 5, 4). Nearest to second segment (10, y, 0) at y=5 is (10, 5, 0).
        # Distance = sqrt((13-10)^2 + (5-5)^2 + 4^2) = 5.0
        res = query_geometry(rows, kind="segment", near={"position": [13.0, 5.0, 4.0], "radius": 5.0})
        self.assertEqual(res["matched_count"], 1)
        self.assertAlmostEqual(res["items"][0]["distance"], 5.0, places=9)


class TestDuplicateAndDegeneratePoints(unittest.TestCase):
    """Verify handling of duplicate native addresses, degenerate geometries, and coincident points."""

    def test_duplicate_native_address_rejected(self):
        rows = [
            {"string_id": 1, "segment_index": 0, "point_index": 0, "x": 0.0, "y": 0.0, "z": 0.0},
            {"string_id": 1, "segment_index": 0, "point_index": 0, "x": 1.0, "y": 1.0, "z": 1.0},
        ]
        with self.assertRaises(ValueError) as ctx:
            query_geometry(rows)
        self.assertIn("Duplicate native point address", str(ctx.exception))

    def test_degenerate_zero_length_segment(self):
        # A segment with two identical vertices (length 0)
        rows = [
            {"string_id": 1, "segment_index": 0, "point_index": 0, "x": 0.0, "y": 0.0, "z": 0.0},
            {"string_id": 1, "segment_index": 0, "point_index": 1, "x": 0.0, "y": 0.0, "z": 0.0},
        ]
        # Query near (0, 3, 4) with radius 5.0
        res = query_geometry(rows, kind="segment", near={"position": [0.0, 3.0, 4.0], "radius": 5.0})
        self.assertEqual(res["matched_count"], 1)
        self.assertAlmostEqual(res["items"][0]["distance"], 5.0, places=9)
        self.assertTrue(res["items"][0]["closed"])
        self.assertEqual(res["items"][0]["point_count"], 2)

    def test_degenerate_single_point_segment(self):
        # A segment with only 1 point
        rows = [
            {"string_id": 1, "segment_index": 0, "point_index": 0, "x": 0.0, "y": 0.0, "z": 0.0},
        ]
        res = query_geometry(rows, kind="segment", near={"position": [0.0, 3.0, 4.0], "radius": 5.0})
        self.assertEqual(res["matched_count"], 1)
        self.assertAlmostEqual(res["items"][0]["distance"], 5.0, places=9)
        self.assertFalse(res["items"][0]["closed"])
        self.assertEqual(res["items"][0]["point_count"], 1)

    def test_coincident_points_in_space_distinct_address(self):
        # Coincident coordinates but distinct point_index addresses are valid
        rows = [
            {"string_id": 1, "segment_index": 0, "point_index": 0, "x": 5.0, "y": 5.0, "z": 5.0},
            {"string_id": 1, "segment_index": 0, "point_index": 1, "x": 5.0, "y": 5.0, "z": 5.0},
        ]
        res = query_geometry(rows, kind="point")
        self.assertEqual(res["matched_count"], 2)
        self.assertEqual(res["items"][0]["point_index"], 0)
        self.assertEqual(res["items"][1]["point_index"], 1)


class TestMultiStringLocalVsFlatIndex(unittest.TestCase):
    """Verify native point_index is local to segment, and flat_index is global enumerate offset."""

    def setUp(self):
        self.rows = [
            # String 1, Segment 0 (2 points)
            {"string_id": 1, "segment_index": 0, "point_index": 0, "x": 0.0, "y": 0.0, "z": 0.0},
            {"string_id": 1, "segment_index": 0, "point_index": 1, "x": 1.0, "y": 0.0, "z": 0.0},
            # String 1, Segment 1 (1 point)
            {"string_id": 1, "segment_index": 1, "point_index": 0, "x": 2.0, "y": 0.0, "z": 0.0},
            # String 2, Segment 0 (2 points)
            {"string_id": 2, "segment_index": 0, "point_index": 0, "x": 3.0, "y": 0.0, "z": 0.0},
            {"string_id": 2, "segment_index": 0, "point_index": 1, "x": 4.0, "y": 0.0, "z": 0.0},
        ]

    def test_local_vs_flat_index_consistency(self):
        res = query_geometry(self.rows, kind="point")
        self.assertEqual(res["total_objects"], 5)
        self.assertEqual(res["matched_count"], 5)

        expected_indices = [
            (1, 0, 0, 0),
            (1, 0, 1, 1),
            (1, 1, 0, 2),
            (2, 0, 0, 3),
            (2, 0, 1, 4),
        ]
        for item, (exp_sid, exp_seg, exp_pt, exp_flat) in zip(res["items"], expected_indices):
            self.assertEqual(item["string_id"], exp_sid)
            self.assertEqual(item["segment_index"], exp_seg)
            self.assertEqual(item["point_index"], exp_pt)
            self.assertEqual(item["flat_index"], exp_flat)
            # Verify move_point compatibility: row at flat_index matches point identity
            self.assertEqual(self.rows[exp_flat]["string_id"], exp_sid)
            self.assertEqual(self.rows[exp_flat]["segment_index"], exp_seg)
            self.assertEqual(self.rows[exp_flat]["point_index"], exp_pt)

    def test_segment_endpoint_flat_indices(self):
        res = query_geometry(self.rows, kind="segment")
        self.assertEqual(res["total_objects"], 3)

        # Segment (1, 0): flat 0 to 1
        seg0 = res["items"][0]
        self.assertEqual(seg0["start_flat_index"], 0)
        self.assertEqual(seg0["end_flat_index"], 1)
        self.assertEqual(seg0["start_point_index"], 0)
        self.assertEqual(seg0["end_point_index"], 1)

        # Segment (1, 1): flat 2 to 2
        seg1 = res["items"][1]
        self.assertEqual(seg1["start_flat_index"], 2)
        self.assertEqual(seg1["end_flat_index"], 2)

        # Segment (2, 0): flat 3 to 4
        seg2 = res["items"][2]
        self.assertEqual(seg2["start_flat_index"], 3)
        self.assertEqual(seg2["end_flat_index"], 4)


class TestPaginationAndExpectMismatch(unittest.TestCase):
    """Verify pagination limits, offsets, has_more, and pre-pagination expect_count assertions."""

    def setUp(self):
        # Generate 25 points
        self.rows = [
            {"string_id": 1, "segment_index": 0, "point_index": i, "x": float(i), "y": 0.0, "z": 0.0}
            for i in range(25)
        ]

    def test_pagination_sequence(self):
        # Page 0: 0..10
        p0 = query_geometry(self.rows, kind="point", offset=0, limit=10)
        self.assertEqual(p0["total_objects"], 25)
        self.assertEqual(p0["matched_count"], 25)
        self.assertEqual(p0["returned_count"], 10)
        self.assertTrue(p0["has_more"])
        self.assertEqual(p0["next_offset"], 10)
        self.assertEqual([it["flat_index"] for it in p0["items"]], list(range(0, 10)))

        # Page 1: 10..20
        p1 = query_geometry(self.rows, kind="point", offset=p0["next_offset"], limit=10)
        self.assertEqual(p1["returned_count"], 10)
        self.assertTrue(p1["has_more"])
        self.assertEqual(p1["next_offset"], 20)
        self.assertEqual([it["flat_index"] for it in p1["items"]], list(range(10, 20)))

        # Page 2: 20..25 (last page)
        p2 = query_geometry(self.rows, kind="point", offset=p1["next_offset"], limit=10)
        self.assertEqual(p2["returned_count"], 5)
        self.assertFalse(p2["has_more"])
        self.assertIsNone(p2["next_offset"])
        self.assertEqual([it["flat_index"] for it in p2["items"]], list(range(20, 25)))

    def test_offset_beyond_matched_count(self):
        res = query_geometry(self.rows, kind="point", offset=50, limit=10)
        self.assertEqual(res["matched_count"], 25)
        self.assertEqual(res["returned_count"], 0)
        self.assertFalse(res["has_more"])
        self.assertIsNone(res["next_offset"])
        self.assertEqual(res["items"], [])

    def test_expect_count_success_and_actionable_mismatch(self):
        # Exact match succeeds
        res = query_geometry(self.rows, kind="point", expect_count=25)
        self.assertEqual(res["matched_count"], 25)

        # Expect count 0 on non-matching query
        res_zero = query_geometry(self.rows, kind="point", string_ids=999, expect_count=0)
        self.assertEqual(res_zero["matched_count"], 0)

        # Mismatch raises ValueError with informative message
        with self.assertRaises(ValueError) as ctx:
            query_geometry(self.rows, kind="point", expect_count=20)
        msg = str(ctx.exception)
        self.assertIn("expected 20", msg)
        self.assertIn("matched 25", msg)

    def test_invalid_limit_and_offset_bounds(self):
        with self.assertRaises(ValueError):
            query_geometry(self.rows, limit=0)
        with self.assertRaises(ValueError):
            query_geometry(self.rows, limit=201)
        with self.assertRaises(ValueError):
            query_geometry(self.rows, offset=-1)


class TestDescriptionsMatching(unittest.TestCase):
    """Verify exact literal description matching and ANY-vertex semantics for segments and strings."""

    def setUp(self):
        self.rows = [
            # String 1, Segment 0: 2 points with differing descriptions
            {"string_id": 1, "segment_index": 0, "point_index": 0, "x": 0.0, "y": 0.0, "z": 0.0, "d1": "ore", "d2": "top"},
            {"string_id": 1, "segment_index": 0, "point_index": 1, "x": 1.0, "y": 0.0, "z": 0.0, "d1": "waste", "d2": "bottom"},
            # String 1, Segment 1: 1 point with empty description
            {"string_id": 1, "segment_index": 1, "point_index": 0, "x": 2.0, "y": 0.0, "z": 0.0, "d1": "", "d2": "bottom"},
            # String 2, Segment 0: 1 point with empty description
            {"string_id": 2, "segment_index": 0, "point_index": 0, "x": 3.0, "y": 0.0, "z": 0.0, "d1": ""},
        ]

    def test_point_exact_literal_and_empty_descriptions(self):
        # Match "ore"
        res_ore = query_geometry(self.rows, kind="point", descriptions={"d1": "ore"})
        self.assertEqual(res_ore["matched_count"], 1)
        self.assertEqual(res_ore["items"][0]["flat_index"], 0)
        self.assertEqual(res_ore["items"][0]["descriptions"]["d1"], "ore")
        self.assertEqual(res_ore["items"][0]["d1"], "ore")

        # Match empty description
        res_empty = query_geometry(self.rows, kind="point", descriptions={"d1": ""})
        self.assertEqual(res_empty["matched_count"], 2)
        self.assertEqual([it["flat_index"] for it in res_empty["items"]], [2, 3])
        self.assertEqual(res_empty["items"][0]["descriptions"]["d1"], "")
        self.assertEqual(res_empty["items"][0]["d1"], "")

    def test_segment_any_vertex_semantics(self):
        # Segment (1, 0) has vertices with "ore" and "waste"
        # Filtering for "ore" should match the entire segment
        res_seg_ore = query_geometry(self.rows, kind="segment", descriptions={"d1": "ore"})
        self.assertEqual(res_seg_ore["matched_count"], 1)
        self.assertEqual(res_seg_ore["items"][0]["string_id"], 1)
        self.assertEqual(res_seg_ore["items"][0]["segment_index"], 0)

        # Filtering for "waste" also matches segment (1, 0)
        res_seg_waste = query_geometry(self.rows, kind="segment", descriptions={"d1": "waste"})
        self.assertEqual(res_seg_waste["matched_count"], 1)
        self.assertEqual(res_seg_waste["items"][0]["segment_index"], 0)

        # Filtering for non-existent text matches 0
        res_seg_none = query_geometry(self.rows, kind="segment", descriptions={"d1": "overburden"})
        self.assertEqual(res_seg_none["matched_count"], 0)

    def test_string_any_vertex_semantics(self):
        # String 1 has a vertex with "ore", so filtering kind="string" matches String 1
        res_str = query_geometry(self.rows, kind="string", descriptions={"d1": "ore"})
        self.assertEqual(res_str["matched_count"], 1)
        self.assertEqual(res_str["items"][0]["string_id"], 1)

    def test_invalid_description_fields(self):
        with self.assertRaises(ValueError):
            query_geometry(self.rows, descriptions={"d0": "invalid"})
        with self.assertRaises(ValueError):
            query_geometry(self.rows, descriptions={"d101": "invalid"})
        with self.assertRaises(ValueError):
            query_geometry(self.rows, descriptions={"name": "invalid"})
        with self.assertRaises(TypeError):
            query_geometry(self.rows, descriptions={"d1": 123})  # non-string value


class TestNonfiniteAndBooleansRejection(unittest.TestCase):
    """Verify nonfinite coordinates, boolean-as-number rejection, and interface boundary checks."""

    def test_nonfinite_coordinates_in_row_rejected(self):
        for val in (float("nan"), float("inf"), float("-inf")):
            bad_rows = [{"string_id": 1, "segment_index": 0, "point_index": 0, "x": val, "y": 0.0, "z": 0.0}]
            with self.assertRaises(ValueError):
                query_geometry(bad_rows)

    def test_booleans_in_coordinates_rejected(self):
        bad_rows = [{"string_id": 1, "segment_index": 0, "point_index": 0, "x": True, "y": 0.0, "z": 0.0}]
        with self.assertRaises(TypeError) as ctx:
            query_geometry(bad_rows)
        self.assertIn("cannot be a boolean", str(ctx.exception))

    def test_booleans_in_arguments_rejected(self):
        valid_rows = [{"string_id": 1, "segment_index": 0, "point_index": 0, "x": 0.0, "y": 0.0, "z": 0.0}]

        with self.assertRaises(TypeError):
            query_geometry(valid_rows, string_ids=True)
        with self.assertRaises(TypeError):
            query_geometry(valid_rows, string_ids=[True])
        with self.assertRaises(TypeError):
            query_geometry(valid_rows, segment_index=False)
        with self.assertRaises(TypeError):
            query_geometry(valid_rows, offset=True)
        with self.assertRaises(TypeError):
            query_geometry(valid_rows, limit=False)
        with self.assertRaises(TypeError):
            query_geometry(valid_rows, expect_count=True)
        with self.assertRaises(TypeError):
            query_geometry(valid_rows, near={"position": [True, 0.0, 0.0], "radius": 5.0})
        with self.assertRaises(TypeError):
            query_geometry(valid_rows, near={"position": [0.0, 0.0, 0.0], "radius": True})
        with self.assertRaises(TypeError):
            query_geometry(valid_rows, bbox={"min": [True, 0.0, 0.0], "max": [1.0, 1.0, 1.0]})

    def test_inverted_bounds_rejected(self):
        valid_rows = [{"string_id": 1, "segment_index": 0, "point_index": 0, "x": 0.0, "y": 0.0, "z": 0.0}]
        with self.assertRaises(ValueError) as ctx:
            query_geometry(valid_rows, bbox={"min": [10.0, 0.0, 0.0], "max": [5.0, 0.0, 0.0]})
        self.assertIn("Inverted bbox", str(ctx.exception))

    def test_unknown_fields_rejected_at_interface(self):
        valid_rows = [{"string_id": 1, "segment_index": 0, "point_index": 0, "x": 0.0, "y": 0.0, "z": 0.0}]
        with self.assertRaises(ValueError):
            query_geometry(valid_rows, bbox={"min": [0.0, 0.0, 0.0], "max": [1.0, 1.0, 1.0], "extra": 1})
        with self.assertRaises(ValueError):
            query_geometry(valid_rows, near={"position": [0.0, 0.0, 0.0], "radius": 1.0, "extra": 1})
        with self.assertRaises(ValueError):
            query_geometry([{"string_id": 1, "segment_index": 0, "point_index": 0, "x": 0.0, "y": 0.0, "z": 0.0, "unknown_col": "val"}])
        with self.assertRaises(TypeError):
            query_geometry(valid_rows, unexpected_param=123)


class TestNoMutation(unittest.TestCase):
    """Verify query_geometry does not mutate input rows, dicts, or filter parameters."""

    def test_inputs_unmodified(self):
        rows = [
            {"string_id": 1, "segment_index": 0, "point_index": 0, "x": 0.0, "y": 0.0, "z": 0.0, "d1": "A"},
            {"string_id": 1, "segment_index": 0, "point_index": 1, "x": 10.0, "y": 0.0, "z": 0.0, "d1": "B"},
            {"string_id": 2, "segment_index": 0, "point_index": 0, "x": 0.0, "y": 3.0, "z": 4.0, "d1": ""},
        ]
        rows_copy = copy.deepcopy(rows)

        bbox = {"min": [0.0, 0.0, 0.0], "max": [10.0, 10.0, 10.0]}
        bbox_copy = copy.deepcopy(bbox)

        near = {"position": [0.0, 0.0, 0.0], "radius": 10.0}
        near_copy = copy.deepcopy(near)

        desc = {"d1": "A"}
        desc_copy = copy.deepcopy(desc)

        _ = query_geometry(rows, kind="point", bbox=bbox, near=near, descriptions=desc)
        self.assertEqual(rows, rows_copy)
        self.assertEqual(bbox, bbox_copy)
        self.assertEqual(near, near_copy)
        self.assertEqual(desc, desc_copy)

        _ = query_geometry(rows, kind="segment", bbox=bbox, near=near, descriptions=desc)
        self.assertEqual(rows, rows_copy)

        _ = query_geometry(rows, kind="string", bbox=bbox, near=near, descriptions=desc)
        self.assertEqual(rows, rows_copy)


class TestZeroIDsAndIndicesPreserved(unittest.TestCase):
    """Verify string_id=0, segment_index=0, and empty descriptions are preserved and queryable."""

    def test_zero_id_and_empty_desc(self):
        rows = [
            {"string_id": 0, "segment_index": 0, "point_index": 0, "x": 0.0, "y": 0.0, "z": 0.0, "d1": ""},
            {"string_id": 1, "segment_index": 0, "point_index": 0, "x": 5.0, "y": 5.0, "z": 5.0, "d1": "valid"},
        ]
        # Query string_ids=0
        res_s0 = query_geometry(rows, kind="point", string_ids=0)
        self.assertEqual(res_s0["matched_count"], 1)
        self.assertEqual(res_s0["items"][0]["string_id"], 0)

        # Query string_ids with range iterable
        res_range = query_geometry(rows, kind="point", string_ids=range(0, 2))
        self.assertEqual(res_range["matched_count"], 2)

        # Query segment_index=0
        res_seg0 = query_geometry(rows, kind="point", segment_index=0)
        self.assertEqual(res_seg0["matched_count"], 2)

        # Query descriptions={"d1": ""}
        res_d_empty = query_geometry(rows, kind="point", descriptions={"d1": ""})
        self.assertEqual(res_d_empty["matched_count"], 1)
        self.assertEqual(res_d_empty["items"][0]["string_id"], 0)
        self.assertEqual(res_d_empty["items"][0]["descriptions"]["d1"], "")
        self.assertEqual(res_d_empty["items"][0]["d1"], "")


class TestSegmentAndStringMetadata(unittest.TestCase):
    """Verify segment and string metadata (counts, closure, endpoints, XYZ bounds)."""

    def test_closed_segment(self):
        # Closed triangle in 3D
        rows = [
            {"string_id": 1, "segment_index": 0, "point_index": 0, "x": 0.0, "y": 0.0, "z": 0.0},
            {"string_id": 1, "segment_index": 0, "point_index": 1, "x": 5.0, "y": 0.0, "z": 0.0},
            {"string_id": 1, "segment_index": 0, "point_index": 2, "x": 0.0, "y": 5.0, "z": 0.0},
            {"string_id": 1, "segment_index": 0, "point_index": 3, "x": 0.0, "y": 0.0, "z": 0.0},
        ]
        res = query_geometry(rows, kind="segment")
        self.assertEqual(res["matched_count"], 1)
        seg = res["items"][0]
        self.assertTrue(seg["closed"])
        self.assertEqual(seg["point_count"], 4)
        self.assertEqual(seg["endpoints"]["start"], [0.0, 0.0, 0.0])
        self.assertEqual(seg["endpoints"]["end"], [0.0, 0.0, 0.0])
        self.assertEqual(seg["bbox"]["min"], [0.0, 0.0, 0.0])
        self.assertEqual(seg["bbox"]["max"], [5.0, 5.0, 0.0])

    def test_open_segment(self):
        rows = [
            {"string_id": 1, "segment_index": 0, "point_index": 0, "x": 1.0, "y": 2.0, "z": 3.0},
            {"string_id": 1, "segment_index": 0, "point_index": 1, "x": 4.0, "y": 5.0, "z": 6.0},
        ]
        res = query_geometry(rows, kind="segment")
        seg = res["items"][0]
        self.assertFalse(seg["closed"])
        self.assertEqual(seg["endpoints"]["start"], [1.0, 2.0, 3.0])
        self.assertEqual(seg["endpoints"]["end"], [4.0, 5.0, 6.0])
        self.assertEqual(seg["bbox"]["min"], [1.0, 2.0, 3.0])
        self.assertEqual(seg["bbox"]["max"], [4.0, 5.0, 6.0])

    def test_string_counts_and_bounds(self):
        rows = [
            {"string_id": 1, "segment_index": 0, "point_index": 0, "x": 0.0, "y": 0.0, "z": 0.0},
            {"string_id": 1, "segment_index": 0, "point_index": 1, "x": 10.0, "y": 0.0, "z": 0.0},
            {"string_id": 1, "segment_index": 1, "point_index": 0, "x": 0.0, "y": 20.0, "z": 5.0},
        ]
        res = query_geometry(rows, kind="string")
        self.assertEqual(res["matched_count"], 1)
        st = res["items"][0]
        self.assertEqual(st["string_id"], 1)
        self.assertEqual(st["segment_count"], 2)
        self.assertEqual(st["point_count"], 3)
        self.assertEqual(st["bbox"]["min"], [0.0, 0.0, 0.0])
        self.assertEqual(st["bbox"]["max"], [10.0, 20.0, 5.0])

    def test_empty_rows(self):
        for kind in ("point", "segment", "string"):
            res = query_geometry([], kind=kind)
            self.assertEqual(res["total_objects"], 0)
            self.assertEqual(res["matched_count"], 0)
            self.assertEqual(res["returned_count"], 0)
            self.assertFalse(res["has_more"])
            self.assertIsNone(res["next_offset"])
            self.assertEqual(res["items"], [])


class TestSyntheticInputsVerification(unittest.TestCase):
    """Verify query_geometry on project inputs.json synthetic rows fixture."""

    def setUp(self):
        self.rows = [
            {
                "string_id": 1,
                "segment_index": 0,
                "point_index": 0,
                "x": 0,
                "y": 0,
                "z": 0,
                "d1": "A"
            },
            {
                "string_id": 1,
                "segment_index": 0,
                "point_index": 1,
                "x": 10,
                "y": 0,
                "z": 0,
                "d1": "B"
            },
            {
                "string_id": 2,
                "segment_index": 0,
                "point_index": 0,
                "x": 0,
                "y": 3,
                "z": 4,
                "d1": ""
            }
        ]
    def test_synthetic_fixture_points(self):
        res = query_geometry(self.rows, kind="point")
        self.assertEqual(res["total_objects"], 3)
        self.assertEqual(res["matched_count"], 3)
        self.assertEqual(res["items"][0]["d1"], "A")
        self.assertEqual(res["items"][1]["d1"], "B")
        self.assertEqual(res["items"][2]["d1"], "")

    def test_synthetic_fixture_segments(self):
        res = query_geometry(self.rows, kind="segment")
        self.assertEqual(res["total_objects"], 2)
        self.assertEqual(res["matched_count"], 2)
        self.assertEqual(res["items"][0]["string_id"], 1)
        self.assertEqual(res["items"][0]["point_count"], 2)
        self.assertEqual(res["items"][1]["string_id"], 2)
        self.assertEqual(res["items"][1]["point_count"], 1)

    def test_synthetic_fixture_strings(self):
        res = query_geometry(self.rows, kind="string")
        self.assertEqual(res["total_objects"], 2)
        self.assertEqual(res["matched_count"], 2)
        self.assertEqual(res["items"][0]["string_id"], 1)
        self.assertEqual(res["items"][1]["string_id"], 2)


if __name__ == "__main__":
    unittest.main()

