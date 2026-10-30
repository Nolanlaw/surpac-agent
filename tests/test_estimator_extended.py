"""Native parameter rendering and independent published Surpac orientation audit."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tools")]
from deposit_estimator_macros import estimator_settings, prediction_settings, render_estimator
from surpac_bridge.geostat import model_correlation, rotation_matrix_zxy, predict
import numpy as np


class ExtendedEstimatorTests(unittest.TestCase):
    def parameters(self, method="idw"):
        p = dict(cell_size_m=10., radius_m=100., power=2., minimum_samples=3, maximum_samples=15,
                 per_hole=3, minimum_holes=1, method=method,
                 anisotropy=dict(rotation=[20., 40., 60.], semi_ratio=2., minor_ratio=3.))
        if method == "ordinary_kriging":
            p["variogram"] = dict(model="nested_spherical", total_sill=10., nugget_fraction=.1,
                structures=[dict(range_m=20., partial_sill_fraction=.25), dict(range_m=80., partial_sill_fraction=.75)],
                evidence="Synthetic engineering scenario, not fitted geology")
        return p

    def test_rotation_matches_official_ellipsoid_audit_after_str_y_x_order_conversion(self):
        # Installed ellpvis.htm example: bearing20/plunge40/dip60,
        # major radius10, major/semi2, major/minor3; native STR is Y,X,Z.
        native_xyz = np.array([[1.397, -3.471, 3.317], [2.620, 7.198, 6.428], [-3.079, -.019, 1.277]])
        matrix = rotation_matrix_zxy([20., 40., 60.])
        axes = (matrix @ np.diag([5., 10., 10./3.])).T
        np.testing.assert_allclose(axes, native_xyz, atol=.0006, rtol=0)

    def test_idw_renders_all3_native_rotations_and_distinct_ratios(self):
        text = render_estimator(ROOT, self.parameters())
        for field in ('axis_1="20"', 'axis_2="40"', 'axis_3="60"', 'semimajfact="2"', 'minorfact="3"'):
            self.assertIn(field, text)
        prediction = prediction_settings(self.parameters())
        self.assertNotIn("axis", prediction)
        self.assertNotIn("ratio", prediction)
        self.assertEqual(prediction["rotation"], [20., 40., 60.])

    def test_nested_sill_and_rotations_render_without_changing_source_templates(self):
        text = render_estimator(ROOT, self.parameters("ordinary_kriging"))
        for field in ('model="NESTED SPHERICAL"', 'numstruct="2"', 'co="1"', 'c1="2.25"', 'c2="6.75"',
                      'a1="20"', 'a2="80"', 'azimuth2="20"', 'plunge2="40"', 'dip2="60"',
                      'minor_ratio1="3"', 'minor_ratio2="3"'):
            self.assertIn(field, text)
        self.assertNotIn("@", text)
        self.assertEqual(text.count('set status [ SclFunction "BM FILL OK"'), 1)

    def test_nested_correlation_is_sum_of_spherical_structures(self):
        config = prediction_settings(self.parameters("ordinary_kriging"))
        # At20 the first spherical structure is zero, second h/a=.25.
        self.assertAlmostEqual(float(model_correlation(20., config)), .75 * (1 - 1.5*.25 + .5*.25**3))
        self.assertAlmostEqual(float(model_correlation(0., config)), 1.)
        self.assertAlmostEqual(float(model_correlation(80., config)), 0.)

    def test_nested_ordinary_kriging_exact_sample_and_weights(self):
        config = prediction_settings(self.parameters("ordinary_kriging"))
        config.update(minimum=1, maximum=3, per_hole=3, radius_m=1000)
        samples = [dict(xyz=xyz, hole_id=str(i), grade=grade, length_m=1.)
                   for i, (xyz, grade) in enumerate([([0,0,0], 1.), ([10,0,0], 3.), ([0,10,0], 7.)])]
        result = predict([0,0,0], samples, config)
        self.assertAlmostEqual(result["grade"], 1., places=10)
        self.assertAlmostEqual(sum(result["weights"]), 1., places=10)
        self.assertAlmostEqual(result["variance"], 0., places=10)

    def test_bad_rotations_ratios_and_sill_shares_refuse_before_native(self):
        for change in (dict(rotation=[True,0.,0.],semi_ratio=2.,minor_ratio=3.),
                       dict(rotation=[0.,91.,0.],semi_ratio=2.,minor_ratio=3.),
                       dict(rotation=[0.,0.,0.],semi_ratio=3.,minor_ratio=2.),
                       dict(rotation=[0.,0.,0.],semi_ratio=2.,minor_ratio=3.,axis="y")):
            p = self.parameters()
            p["anisotropy"] = change
            with self.subTest(change=change), self.assertRaises(ValueError):
                estimator_settings(p)
        p = self.parameters("ordinary_kriging")
        p["variogram"]["structures"][0]["partial_sill_fraction"] = .5
        with self.assertRaises(ValueError):
            render_estimator(ROOT, p)


if __name__ == "__main__":
    unittest.main()
