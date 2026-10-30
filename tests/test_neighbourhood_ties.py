"""Distance ties leave several valid nearest-first informing sets."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'tools')]
from surpac_bridge.geostat import equidistant_neighbourhoods, predict
from deposit_workflow import match_native_estimate


class NeighbourhoodTieTests(unittest.TestCase):
    def config(self, **changes):
        return dict(dict(family='idw2', power=2., minimum=1, maximum=3,
                         per_hole=1, radius_m=20.), **changes)

    def samples(self, rows):
        return [dict(xyz=[x, 0., 0.], hole_id=hole, grade=grade, length_m=1.)
                for x, hole, grade in rows]

    def test_same_hole_tie_keeps_closer_other_holes(self):
        samples = self.samples([(2.,'A',1.), (-2.,'A',5.), (1.,'B',3.), (3.,'C',7.)])
        choices = list(equidistant_neighbourhoods([0,0,0], samples, self.config()))
        self.assertEqual({frozenset(c) for c in choices}, {frozenset([0,2,3]), frozenset([1,2,3])})
        baseline = predict([0,0,0], samples, self.config())
        alternative = predict([0,0,0], samples, self.config(), indices=[1,2,3])
        self.assertNotEqual(baseline['grade'], alternative['grade'])
        self.assertEqual(baseline['average_distance_m'], alternative['average_distance_m'])
        self.assertEqual(baseline['indices'], predict([0,0,0], samples, self.config())['indices'])

    def test_global_boundary_tie_and_per_hole_cap(self):
        samples = self.samples([(1.,'A',1.), (2.,'B',2.), (-2.,'C',3.), (1.,'A',4.)])
        config = self.config(maximum=2)
        choices = list(equidistant_neighbourhoods([0,0,0], samples, config))
        self.assertEqual(len(choices),4)
        for c in choices:
            self.assertEqual(len({samples[i]['hole_id'] for i in c}),2)

    def test_strictly_farther_choice_and_duplicate_are_rejected(self):
        samples = self.samples([(1.,'A',1.), (2.,'A',2.), (3.,'B',3.)])
        for indices in ([1,2], [0,0], [True,2]):
            with self.subTest(indices=indices), self.assertRaises(ValueError):
                predict([0,0,0], samples, self.config(maximum=2), indices=indices)

    def test_no_ties_has_one_exhausted_choice(self):
        stats = {}
        samples = self.samples([(1.,'A',1.), (2.,'B',2.), (3.,'C',3.)])
        choices = list(equidistant_neighbourhoods([0,0,0], samples, self.config(maximum=2), stats=stats))
        self.assertEqual(choices, [[0,1]])
        self.assertTrue(stats['enumeration_complete'])
        self.assertFalse(stats['truncated'])

    def test_budget_is_explicit_and_not_reported_exhaustive(self):
        stats = {}
        samples = self.samples([(1.,'A',1.), (-1.,'B',2.)])
        choices = list(equidistant_neighbourhoods([0,0,0], samples, self.config(maximum=1), max_candidates=1, stats=stats))
        self.assertEqual(len(choices),1)
        self.assertTrue(stats['truncated'])
        self.assertFalse(stats['enumeration_complete'])

    def test_native_comparison_accepts_only_tied_set_with_all_metrics(self):
        samples = self.samples([(2.,'A',1.), (-2.,'A',5.), (1.,'B',3.), (3.,'C',7.)])
        config = self.config()
        alternative = predict([0,0,0], samples, config, indices=[1,2,3])
        block = dict(block_index='synthetic', grade=alternative['grade'], n_samples=3, n_holes=3,
                     nearest=alternative['nearest_distance_m'], avgdist=alternative['average_distance_m'])
        got, errors, witness = match_native_estimate([0,0,0], samples, config, block, 2)
        self.assertEqual(got['grade'], alternative['grade'])
        self.assertFalse(witness['actual_native_informing_ids_verified'])
        self.assertEqual(errors['grade'],0.)
        for field in ('grade','n_samples','n_holes','nearest','avgdist'):
            wrong = dict(block)
            wrong[field] += 1.
            with self.subTest(field=field), self.assertRaises(ValueError):
                match_native_estimate([0,0,0], samples, config, wrong, 2)

    def test_kriging_variance_and_negative_weights_cannot_be_ignored(self):
        samples = self.samples([(1.,'A',1.), (2.,'B',2.), (3.,'C',3.)])
        config = self.config(family='ok', total_sill=1., nugget_fraction=.1, model='spherical', range_m=10.)
        p = predict([0,0,0], samples, config)
        block = dict(block_index='synthetic', grade=p['grade'], n_samples=p['samples'], n_holes=p['holes'],
                     nearest=p['nearest_distance_m'], avgdist=p['average_distance_m'],
                     krigvar=p['variance'], negweights=p['negative_weights'])
        self.assertIsNone(match_native_estimate([0,0,0], samples, config, block, 1)[2])
        for field in ('krigvar','negweights'):
            wrong = dict(block)
            wrong[field] += 1.
            with self.subTest(field=field), self.assertRaises(ValueError):
                match_native_estimate([0,0,0], samples, config, wrong, 1)


if __name__ == '__main__':
    unittest.main()
