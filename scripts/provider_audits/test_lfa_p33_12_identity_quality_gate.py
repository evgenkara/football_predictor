import unittest
from lfa_p33_12_identity_quality_gate import date_evidence, classify_entry, construct_report


def example(kind='OVERLAP', cands=None):
    return {'lfa_id': 'x', 'kind': kind, 'classification': 'SINGLE',
            'lfa_calendar_days': ['2026-10-09', '2026-10-10'],
            'candidates': cands if cands is not None else []}


def candidate(provider=True, offsets=None):
    return {
        'canonical_match_id': 101,
        'minutes_offset_per_calendar_day': offsets or {'2026-10-09': 0.0, '2026-10-10': -1440.0},
        'canonical_external_id_providers': {'api_football': 1} if provider else {},
    }


class P3312Tests(unittest.TestCase):
    def test_single_with_independent_canonical_date(self):
        self.assertEqual(date_evidence(example(cands=[candidate()])), '2026-10-09')

    def test_requires_existing_api_football_provider(self):
        self.assertIsNone(date_evidence(example(cands=[candidate(provider=False)])))

    def test_no_promotion_with_two_candidates(self):
        self.assertIsNone(date_evidence(example(cands=[candidate(), candidate()])))

    def test_no_promotion_when_both_days_too_close(self):
        self.assertIsNone(date_evidence(example(cands=[candidate(offsets={
            '2026-10-09': 5, '2026-10-10': 10})])))

    def test_overlap_without_candidate_unresolved(self):
        x = classify_entry(example())
        self.assertEqual(x['status'], 'UNRESOLVED_NO_CANONICAL_CANDIDATE')
        self.assertFalse(x['lfa_identity_mapping_verified'])

    def test_prospective_always_http_denied(self):
        x = classify_entry(example(kind='PROSPECTIVE_ARCHIVE', cands=[candidate()]))
        self.assertEqual(x['status'], 'STALE_ARCHIVE_CANDIDATE_HTTP_NOT_AUTHORIZED')
        self.assertFalse(x['lfa_identity_mapping_verified'])

    def test_p32_single_match_not_coverage(self):
        x = classify_entry(example(kind='P32_ONE_MATCH'))
        self.assertEqual(x['status'], 'ONE_MATCH_P32_CLOSED_NOT_POPULATION_EVIDENCE')

    def test_chain_rejects_wrong_sha(self):
        s10 = {'protocol': 'LFA_P33_10_PRODUCTION_READ_ONLY_CROSSMATCH',
               'production_database': 'football_predictor', 'overlap_lfa_ids': 34,
               'prospective_lfa_ids': 10, 'unique_targets': 45,
               'direct_external_hits': [], 'direct_link_hits': [],
               'canonical_rows_scanned': 3296}
        s11 = {'protocol': 'LFA_P33_11_CANONICAL_PROVENANCE_READ_ONLY',
               'p33_10_sha256': 'bad', 'rows': []}
        with self.assertRaises(ValueError):
            construct_report(s10, s11, 'expected', 'sha11')


if __name__ == '__main__':
    unittest.main()
