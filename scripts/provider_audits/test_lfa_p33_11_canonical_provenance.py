import unittest
from lfa_p33_11_canonical_provenance import (
    validate_id, minute_offsets, candidate_entries, attach_provenance,
)


class P3311Tests(unittest.TestCase):
    def test_positive_integer_only(self):
        self.assertEqual(validate_id(4), 4)
        for value in (-1, 0, '4', True, 3.14):
            with self.assertRaises(ValueError):
                validate_id(value)

    def test_two_day_offset(self):
        got = minute_offsets('2026-10-10T01:10:00+00:00', '01:10',
                             ['2026-10-09', '2026-10-10'])
        self.assertEqual(got['2026-10-09'], 1440)
        self.assertEqual(got['2026-10-10'], 0)

    def test_nonzero_and_timezone(self):
        got = minute_offsets('2026-10-10T01:25:00+00:00', '01:10', ['2026-10-10'])
        self.assertEqual(got['2026-10-10'], 15)

    def test_reject_naive(self):
        with self.assertRaises(ValueError):
            minute_offsets('2026-10-10T01:10:00', '01:10', ['2026-10-10'])

    def test_candidates_not_confirmed(self):
        sample = {'overlap_evidence': {'x': {
            'classification':'SINGLE_TEXT_CLOCK_CANDIDATE_2026-10-09',
            'candidates':[{'canonical_match_id':4,
                           'canonical_kickoff_utc':'2026-10-09T21:00:00+00:00',
                           'home_similarity':1,'away_similarity':1}]}},
            'prospective_evidence':{}, 'p32_evidence': []}
        target={'x':{'clock':'21:00','dates':['2026-10-09','2026-10-10'],
                     'home':'A','away':'B','league':'L'},
                'p32':{'clock':'20:00','dates':['2026-10-10'],
                       'home':'C','away':'D','league':'L'}}
        rows, ids = candidate_entries(sample, target, ['x'], [], 'p32')
        self.assertEqual(ids, [4])
        self.assertEqual(rows[0]['candidates'][0]['identity_status'],
                         'UNVERIFIED_TEXT_AND_CLOCK_CANDIDATE')

    def test_provenance_cannot_promote_identity(self):
        rows=[{'candidates':[{'canonical_match_id':4}]}]
        attach_provenance(rows,
                          [{'match_id':4, 'provider':'api_football', 'external_id':'99'}],
                          [{'match_id':4, 'provider_id':'1', 'source_kickoff':None}])
        c=rows[0]['candidates'][0]
        self.assertEqual(c['canonical_external_id_count'], 1)
        self.assertIn('DO NOT establish', c['important_limit'])


if __name__ == '__main__':
    unittest.main()
