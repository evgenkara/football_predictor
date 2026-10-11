import unittest
from unittest.mock import patch
from lfa_p25_shadow_projection import assess_field, finite_pair, totals, make_projection


class P25Tests(unittest.TestCase):
    def test_zero_not_missing(self):
        self.assertEqual(finite_pair([0, 0]), [0.0, 0.0])

    def test_partial_missing(self):
        self.assertIsNone(finite_pair([None, 1]))

    def test_nan_rejected(self):
        self.assertIsNone(finite_pair([1, float('nan')]))

    def test_negative_rejected(self):
        self.assertIsNone(finite_pair([-1, 2]))

    def test_bool_rejected(self):
        self.assertIsNone(finite_pair([True, 2]))

    def test_bad_shape_rejected(self):
        self.assertIsNone(finite_pair([1]))

    def test_identical_does_not_promote(self):
        o = assess_field('shots', 10., 10.)
        self.assertEqual(o['status'], 'AGREE_EXACT')
        self.assertIsNone(o['canonical_merged_value'])
        self.assertFalse(o['model_use_permitted'])

    def test_disagree_not_merged(self):
        o = assess_field('shots', 5., 0.)
        self.assertEqual(o['status'], 'DISAGREE_NO_MERGE')
        self.assertEqual(o['absolute_difference'], 5.)
        self.assertIsNone(o['canonical_merged_value'])

    def test_single_source(self):
        self.assertEqual(assess_field('expected_goals', 1.2, None)['status'], 'LFA_ONLY')
        self.assertEqual(assess_field('corners', None, 3)['status'], 'API_ONLY')

    def test_both_absent(self):
        self.assertEqual(assess_field('possession', None, None)['status'], 'BOTH_ABSENT')

    @patch('lfa_p25_shadow_projection.p21.assess_pair',
           return_value={'status': 'VALID_RESEARCH_PAIR', 'gap_seconds': .1})
    def test_projection_xg_and_zero_placeholder_review(self, unused):
        t = {'canonical_id': 10, 'external_id': 'lfa-match-01',
             'api_fixture_id': '42', 'api_home_team_id': '100',
             'api_away_team_id': '200', 'research_bucket': 'P13_STRONG',
             'api_raw_core': True}
        lfa = {'payload_sha256': 'lfa_hash', 'fetched_at_utc': '2026-10-10T10:00:00Z',
               'payload': {'data': {'stats': [
                   {'label': 'Total Shots', 'home': '5', 'away': '7'},
                   {'label': 'Expected Goals (xG)', 'home': '0.00', 'away': '0.00'},
               ]}}}
        api = {'payload_sha256': 'api_hash', 'fetched_at_utc': '2026-10-10T10:00:01Z',
               'payload': {'response': [
                   {'team': {'id': 100}, 'statistics': [
                       {'type': 'Total Shots', 'value': 5},
                       {'type': 'expected_goals', 'value': 0.3}]},
                   {'team': {'id': 200}, 'statistics': [
                       {'type': 'Total Shots', 'value': 7},
                       {'type': 'expected_goals', 'value': 0.4}]},
               ]}}
        r = make_projection(t, lfa, api, 'P21')
        self.assertEqual(r['fields']['home_shots']['status'], 'AGREE_EXACT')
        self.assertEqual(r['fields']['home_expected_goals']['status'], 'DISAGREE_NO_MERGE')
        self.assertIn('XG_ZERO_ZERO_PLACEHOLDER_POSSIBLE',
                      r['fields']['away_expected_goals']['review_reasons'])
        self.assertIsNone(r['fields']['home_expected_goals']['canonical_merged_value'])

    @patch('lfa_p25_shadow_projection.p21.assess_pair',
           return_value={'status': 'VALID_RESEARCH_PAIR', 'gap_seconds': .1})
    def test_projection_api_empty_lfa_only(self, unused):
        t = {'canonical_id': 11, 'external_id': 'lfa-match-02',
             'api_fixture_id': '43', 'api_home_team_id': '100',
             'api_away_team_id': '200', 'research_bucket': 'P13_STRONG',
             'api_raw_core': False}
        lfa = {'payload_sha256': 'lfa_hash', 'fetched_at_utc': '2026-10-10T10:00:00Z',
               'payload': {'data': {'stats': [
                   {'label': 'Total Shots', 'home': 5, 'away': 7},
                   {'label': 'Expected Goals (xG)', 'home': 1.1, 'away': 0.8}]}}}
        api = {'payload_sha256': 'api_hash', 'fetched_at_utc': '2026-10-10T10:00:01Z',
               'payload': {'results': 0, 'errors': [], 'response': [],
                           'parameters': {'fixture': '43'}}}
        r = make_projection(t, lfa, api, 'P21')
        self.assertEqual(r['fields']['home_shots']['status'], 'LFA_ONLY')
        self.assertEqual(r['fields']['away_expected_goals']['status'], 'LFA_ONLY')
        self.assertFalse(r['fields']['away_expected_goals']['needs_review'])


if __name__ == '__main__':
    unittest.main()
