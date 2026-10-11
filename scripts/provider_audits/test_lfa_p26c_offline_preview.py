"""Pure unit tests; do not touch Django, network, files or databases."""
import unittest
from types import SimpleNamespace
from lfa_p26c_offline_preview import evaluate_row, same_number


class Tests(unittest.TestCase):
    @staticmethod
    def row(xg=None):
        pairs = {'shots': (13, 16), 'shots_on_target': (4, 3),
                 'corners': (7, 8), 'possession': (54, 46),
                 'expected_goals': xg if xg is not None else (None, None)}
        return {'fields': {f'{side}_{field}': {'lfa_value': values[i]}
                for field, values in pairs.items()
                for i, side in enumerate(('home', 'away'))}}

    @staticmethod
    def out(xg=None, conflicts=None, complete=True):
        stats = {'home_shots': 13, 'away_shots': 16,
                 'home_shots_on_goal': 4, 'away_shots_on_goal': 3,
                 'home_corners': 7, 'away_corners': 8,
                 'home_possession': 54, 'away_possession': 46}
        if xg is not None:
            stats.update(home_xg=xg[0], away_xg=xg[1])
        if not complete:
            stats.pop('home_shots')
        return SimpleNamespace(stats=stats, conflicts=conflicts or {})

    def test_exact(self):
        self.assertEqual(evaluate_row(self.row((.78, 1.32)), self.out((.78, 1.32))),
                         (True, True, False, []))

    def test_without_xg(self):
        self.assertEqual(evaluate_row(self.row(), self.out()), (True, False, False, []))

    def test_zero_pair_quarantine(self):
        conf = {'xg': {'reason': 'XG_ZERO_ZERO_PLACEHOLDER_POSSIBLE'}}
        self.assertEqual(evaluate_row(self.row((0, 0)), self.out(conflicts=conf)),
                         (True, False, True, []))

    def test_missing_core_mismatch(self):
        core, xg, review, changes = evaluate_row(self.row(), self.out(complete=False))
        self.assertFalse(core)
        self.assertEqual(changes, [('home_shots', 13, None)])

    def test_nonmatching_field(self):
        row = self.row()
        row['fields']['away_possession']['lfa_value'] = 47
        self.assertEqual(evaluate_row(row, self.out())[3], [('away_possession', 47, 46)])

    def test_bool_not_numeric(self):
        self.assertFalse(same_number(True, 1))

    def test_nan_not_numeric(self):
        self.assertFalse(same_number(float('nan'), 1))

    def test_number_float(self):
        self.assertTrue(same_number(3, 3.0))

    def test_missing(self):
        self.assertTrue(same_number(None, None))


if __name__ == '__main__':
    unittest.main()
