"""Analytic fixtures and falsification checks for the six Phase 4 relations."""

from copy import deepcopy
from itertools import product
from math import prod
from pathlib import Path
import sys
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from surpac_bridge.block_reporting import calculate_block_report, cell_key
from surpac_bridge.geostat import rotation_matrix_zxy
from surpac_bridge.geostat_advanced import compute_qkna
from surpac_bridge.metamorphic_suite import (
    RelationViolation, RigidTransform, check_composite_conservation,
    check_density_scaling, check_inherited_refinement, check_kriging_scaling,
    check_plane_partition, check_reestimated_support, check_rigid_invariance,
)
from surpac_bridge.solid_topology import inspect_solid_topology
from surpac_bridge.trajectory import desurvey


def box(low, high):
    x, y, z = low
    a, b, c = high
    return dict(
        vertices=[(x,y,z), (a,y,z), (a,b,z), (x,b,z),
                  (x,y,c), (a,y,c), (a,b,c), (x,b,c)],
        triangles=[(0,2,1), (0,3,2), (4,5,6), (4,6,7), (0,1,5), (0,5,4),
                   (1,2,6), (1,6,5), (2,3,7), (2,7,6), (3,0,4), (3,4,7)],
    )


def annulus(low, high):
    xy = [(-2,-2), (2,-2), (2,2), (-2,2), (-1,-1), (1,-1), (1,1), (-1,1)]
    triangles = []
    for i in range(4):
        j = (i + 1) % 4
        for a, b, c, d in [(i,j,j+8,i+8), (i+4,i+12,j+12,j+4),
                           (i+8,j+8,j+12,i+12), (i,i+4,j+4,j)]:
            triangles.extend([(a,b,c), (a,c,d)])
    return dict(vertices=[(*point, z) for z in (low, high) for point in xy], triangles=triangles)


def rigid_model():
    return dict(
        drillholes=[dict(collar=dict(x=0, y=0, z=0, max_depth=10, hole_path="LINEAR"),
                        surveys=[dict(depth=0, dip=0, azimuth=0)])],
        mesh=box((-1,-1,-1), (1,1,1)),
        blocks=[dict(id="ore", center=(0,2,0), axes=np.eye(3), size_m=(2,4,1), grade=3),
                dict(id="off-axis", center=(2,0,0), axes=np.eye(3), size_m=(2,4,1), grade=9)],
        search=dict(rotation_deg=(0,12,5), radii=(1,3,1)),
        constraints=[dict(origin=(0,1,0), normal=(1,1,0))],
    )


def measure_inventory(model, *, use_rotations=True):
    hole, = model["drillholes"]
    collar = np.array([hole["collar"][key] for key in "xyz"])
    target = np.array(desurvey(hole["collar"], hole["surveys"], 2)[:3])
    search = model["search"]
    axes = rotation_matrix_zxy(search["rotation_deg"] if use_rotations else (0,12,5))
    selected = []
    for block in model["blocks"]:
        offset = np.array(block["center"]) - collar
        if np.linalg.norm((offset @ axes) / search["radii"]) > 1:
            continue
        if any(np.dot(np.array(block["center"])-plane["origin"], plane["normal"]) < 0
               for plane in model["constraints"]):
            continue
        # Compare the drilled point with the oriented support in its own frame.
        local = np.asarray(block["axes"] if use_rotations else np.eye(3)) @ (target - block["center"])
        if np.all(np.abs(local) <= np.array(block["size_m"]) / 2):
            selected.append(block)
    return dict(volume_m3=inspect_solid_topology(**model["mesh"])["signed_volume_m3"],
                metal=sum(prod(block["size_m"])*2*block["grade"] for block in selected),
                grade_quantiles={0.5: float(np.median([row["grade"] for row in selected]))} if selected else {},
                selected_ids=[row["id"] for row in selected])


class MetamorphicRelations(unittest.TestCase):
    def test_mr1_rigid_translation_and_rotation_preserve_selected_support(self):
        model = rigid_model()
        transform = RigidTransform(90, (100,200,300))
        self.assertEqual(transform.azimuth(0), 270)
        np.testing.assert_allclose(transform.direction((0,1,0)), (-1,0,0), atol=1e-14)

        def measure(value):
            if value is not model:
                self.assertEqual(value["search"]["rotation_deg"], (270,12,5))
                np.testing.assert_allclose(value["blocks"][0]["center"], (98,200,300))
                np.testing.assert_allclose(value["blocks"][0]["axes"],
                                           ((0,1,0), (-1,0,0), (0,0,1)), atol=1e-14)
            return measure_inventory(value)

        before, after = check_rigid_invariance(model, transform, measure)
        for result in (before, after):
            self.assertEqual(result["selected_ids"], ["ore"])
            self.assertAlmostEqual(result["volume_m3"], 8)
            self.assertAlmostEqual(result["metal"], 48)
            self.assertEqual(result["grade_quantiles"], {0.5: 3})
        with self.assertRaisesRegex(RelationViolation, "selected support"):
            check_rigid_invariance(model, transform, lambda value: measure_inventory(value, use_rotations=False))
        for key in ("volume_m3", "metal", "grade_quantiles"):
            with self.subTest(changed=key), self.assertRaises(RelationViolation):
                wrong = {key: {0.5: 99} if key == "grade_quantiles" else 99}
                check_rigid_invariance(model, transform, lambda value: measure(value) | (wrong if value is not model else {}))

    def test_mr2_scales_nugget_and_all_sills_and_rejects_partial_scaling(self):
        samples = [dict(sample_id=name, hole_id=name, xyz=[x,0,0], grade=grade)
                   for name, x, grade in (("a", -.5, 2), ("b", .5, 4))]
        block = dict(center=[0,0,0], size_m=[2,2,2], discretization=[2,1,1])
        search = [dict(candidate_id="paired", radius=2, min_samples=2, max_samples=2, max_per_hole=1)]
        terms = [dict(partial_sill=sill, ranges_m=[10,10,10]) for sill in (.3,.6)]
        models = [dict(model="spherical", nugget=.1, partial_sill=.9, ranges_m=[10,10,10]),
                  dict(model="nested_spherical", nugget=.1, structures=terms)]
        covariance = .9 * (1 - 1.5*.1 + .5*.1**3)
        for model in models:
            with self.subTest(model=model["model"]):
                before, after = check_kriging_scaling(samples, block, model, search, 4)
                self.assertAlmostEqual(before["sigma_b2"], (1+covariance)/2)
                self.assertAlmostEqual(after["sigma_b2"], 8*(1+covariance))
                for result, grade in [(before,3), (after,12)]:
                    row, = result["candidates"]
                    self.assertAlmostEqual(row["estimate"], grade)
                    self.assertAlmostEqual(row["sigma_ok2"], 0)
                    np.testing.assert_allclose(row["weights"], [.5,.5])
                with self.assertRaisesRegex(RelationViolation, "sigma_b2"):
                    check_kriging_scaling(samples, block, model, search, 4,
                                          solve=lambda s, b, v, n: compute_qkna(s, b, dict(v, nugget=.1), n))

    def test_mr3_plane_partitions_preserve_genus_and_nested_cavity(self):
        reports = check_plane_partition(annulus(-2,2), annulus(-2,0), annulus(0,2),
                                        origin=(0,0,0), normal=(0,0,1))
        self.assertEqual([row["shells"][0]["genus"] for row in reports], [1,1,1])
        np.testing.assert_allclose([row["signed_volume_m3"] for row in reports], [48,24,24])
        cavity = box((-1,-1,-1), (1,1,1))

        def hollow(outer):
            return dict(vertices=outer["vertices"] + cavity["vertices"],
                        triangles=outer["triangles"] + [tuple(8+i for i in reversed(face))
                                                        for face in cavity["triangles"]])

        outer = box((-2,-2,-2), (2,2,2))
        upper = box((-2,-2,1.5), (2,2,2))
        lower = box((-2,-2,-2), (2,2,1.5))
        original = hollow(outer)
        reports = check_plane_partition(original, hollow(lower), upper, origin=(0,0,1.5), normal=(0,0,1))
        self.assertEqual([[shell["nesting_depth"] for shell in row["shells"]] for row in reports],
                         [[0,1], [0,1], [0]])
        np.testing.assert_allclose([row["signed_volume_m3"] for row in reports], [56,48,8])
        with self.assertRaisesRegex(RelationViolation, "signed volume"):
            check_plane_partition(original, lower, upper, origin=(0,0,1.5), normal=(0,0,1))
        with self.assertRaisesRegex(RelationViolation, "invalid oriented solid"):
            check_plane_partition(outer, lower, dict(upper, triangles=upper["triangles"][:-1]),
                                  origin=(0,0,1.5), normal=(0,0,1))

    def test_mr3_rejects_volume_transferred_between_sides_despite_matching_caps_and_total(self):
        source = box((-1,-1,-2), (1,1,2))
        lower = box((-1,-1,-3), (1,1,0))
        upper = box((-1,-1,0), (1,1,1))
        with self.assertRaisesRegex(RelationViolation, "signed volume"):
            check_plane_partition(source, lower, upper, origin=(0,0,0), normal=(0,0,1))

    def test_mr4_separates_gaps_missing_samples_tails_caps_and_domains(self):
        def interval(lo, hi, **rest):
            return dict(hole_id="H", from_m=lo, to_m=hi, **rest)

        assays = [interval(0,2,grade=8), interval(2,3,grade=None), interval(4,7,grade=2)]
        domains = [interval(0,5,domain="d1"), interval(5,7,domain="d2")]
        composites = [interval(0,4,domain="d1",length_m=2,grade=5),
                      interval(5,7,domain="d2",length_m=2,grade=2)]
        tails = [interval(4,5,domain="d1")]
        result = check_composite_conservation(assays, domains, composites, tails, cap=5)
        self.assertEqual(result["H","d1"], dict(eligible_m=3, missing_m=2, composite_m=2, tail_m=1,
                                                raw_metal=18, cap_loss=6, composite_metal=10, tail_metal=2))
        self.assertEqual(result["H","d2"]["composite_metal"], 4)
        with self.assertRaisesRegex(RelationViolation, "eligible length"):
            check_composite_conservation(assays, domains, composites, cap=5)
        with self.assertRaisesRegex(RelationViolation, "hard domain"):
            check_composite_conservation(assays, domains, [composites[0], dict(composites[1], from_m=4)],
                                         tails, cap=5)
        for mutation, message in [(dict(length_m=4), "effective length"), (dict(grade=8), "effective metal")]:
            with self.subTest(mutation=mutation), self.assertRaisesRegex(RelationViolation, message):
                check_composite_conservation(assays, domains, [composites[0] | mutation, composites[1]], tails, cap=5)

    def test_mr5_mass_scales_and_partial_and_absent_density_remain_null(self):
        def cell(x, grade):
            return dict(_xorg=x, _yorg=0, _zorg=0, _xext=1, _yext=2, _zext=2, ore_fraction=.5, grade=grade)

        a, b, c = cell(0,4), cell(1,2), cell(2,6)
        domains, density = {"partial": [a,b], "absent": [c]}, {cell_key(a): (2.5,"lab")}
        before, after = check_density_scaling(domains, density, 3, cutoffs=[0,3], grade_unit="percent")
        self.assertEqual([row["volume_m3"] for row in before["partial"]], [4,2])
        self.assertEqual([row["tonnes"] for row in before["partial"]], [None,5])
        self.assertEqual([row["tonnes"] for row in after["partial"]], [None,15])
        self.assertIsNone(after["absent"][1]["contained_metal_tonnes"])
        self.assertAlmostEqual(after["partial"][1]["contained_metal_tonnes"], .6)

        def solve(*args, field, if_complete):
            result = calculate_block_report(*args)
            for row in result["cutoff_rows"]:
                if (row["tonnes"] is not None) == if_complete:
                    row[field] = None if if_complete else row["known_density_tonnes"] or 0
            return result

        for complete in (True, False):
            with self.subTest(complete=complete), self.assertRaises(RelationViolation):
                check_density_scaling(domains, density, 3, cutoffs=[0,3], grade_unit="percent",
                                      solve=lambda *args: solve(*args, field="tonnes", if_complete=complete))

    def test_mr6_distinguishes_inheritance_from_reestimated_change_of_support(self):
        center = np.array([100,200,300])
        axes = np.array([[0,1,0], [-1,0,0], [0,0,1]])
        parent = dict(center=center, size_m=(8,4,2), axes=axes, ore_fraction=1, grade=3)
        children = [dict(parent, center=center+np.array(offset)@axes, size_m=(4,2,1))
                    for offset in product((-2,2), (-1,1), (-.5,.5))]
        self.assertAlmostEqual(check_inherited_refinement(parent, children), 64)
        with self.assertRaisesRegex(RelationViolation, "octant"):
            check_inherited_refinement(parent, [*children[:-1], children[0]])
        with self.assertRaisesRegex(RelationViolation, "inherited grade"):
            check_inherited_refinement(parent, [*children[:-1], dict(children[-1], grade=4)])
        wrong = deepcopy(children)
        wrong[0]["center"] += np.array([0,0,1])
        with self.assertRaisesRegex(RelationViolation, "octant"):
            check_inherited_refinement(parent, wrong)
        covariance = np.ones((8,8)) + 3*np.eye(8)
        report = check_reestimated_support(11/8, covariance, [2,4]*4)
        self.assertEqual(report, dict(parent_variance=11/8, average_child_variance=4,
                                      variance_reduction=21/8, empirical_child_variance=1))
        with self.assertRaisesRegex(RelationViolation, "volume-support variance"):
            check_reestimated_support(4, covariance, [2,4]*4)
        with self.assertRaisesRegex(ValueError, "positive semidefinite"):
            check_reestimated_support(11/8, np.ones((8,8))-np.eye(8), [2,4]*4)


if __name__ == "__main__":
    unittest.main()
