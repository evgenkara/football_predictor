import datetime as dt
import unittest
from unittest.mock import patch

import lfa_p31_prematch_target_plan as p31


class PlanTests(unittest.TestCase):
    def _row(self, i, h, league='a'):
        return dict(lfa_id=str(i), hours_until_kickoff=h, league_id=league,
                    home='A', away='B', utc_kickoff='', home_id='a', away_id='b')

    def test_select_windows(self):
        rows=[self._row(1,1,'l1'),self._row(2,10,'l1'),self._row(3,24,'l2')]
        chosen=p31.select_target_windows(rows,set())
        self.assertEqual(chosen['t1_lineups']['lfa_id'],'1')
        self.assertEqual(chosen['prematch_h2h_injuries']['lfa_id'],'3')

    def test_no_windows(self):
        out=p31.select_target_windows([self._row(1,130)],set())
        self.assertIsNone(out['t1_lineups']);self.assertIsNone(out['prematch_h2h_injuries'])

    def test_prior_candidate_priority(self):
        rows=[self._row(1,1,'l1'),self._row(2,1,'l2'),self._row(3,10,'l3'),self._row(4,10,'l4')]
        out=p31.select_target_windows(rows,{'2','4'})
        self.assertEqual(out['t1_lineups']['lfa_id'],'2')
        self.assertEqual(out['prematch_h2h_injuries']['lfa_id'],'4')

    def test_window_boundaries(self):
        rows=[self._row(1,.49),self._row(2,2.01),self._row(3,5.99),self._row(4,72.01)]
        result=p31.select_target_windows(rows,set())
        self.assertIsNone(result['t1_lineups']);self.assertIsNone(result['prematch_h2h_injuries'])

    def test_frozen_expected_balance(self):
        self.assertEqual(p31.EXPECTED_BALANCE,418-130)

    def test_naive_time_rejected(self):
        with self.assertRaises(ValueError):
            p31.parse_future_candidates(p31.p30.ROOT, dt.datetime(2026,10,10))


if __name__=='__main__': unittest.main()
