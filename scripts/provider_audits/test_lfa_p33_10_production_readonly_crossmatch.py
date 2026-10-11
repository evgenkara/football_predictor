import unittest
from datetime import datetime, timezone
import lfa_p33_10_production_readonly_crossmatch as m

class P3310Tests(unittest.TestCase):
    def test_identifier_rejects_unsafe(self):
        self.assertEqual(m.identifier('football_match'), '"football_match"')
        for x in ('match; DROP TABLE x', 'football.match', 'a"b', ''):
            with self.assertRaises(ValueError): m.identifier(x)

    def test_literal_rejects_unsafe(self):
        self.assertEqual(m.quote_literal('abc123_--'), "'abc123_--'")
        for x in ("abc' OR 1=1", '', 'a b'):
            with self.assertRaises(ValueError): m.quote_literal(x)

    def test_selection_cap(self):
        tables = {'match':'football_match', 'team':'football_team',
            'tournament':'football_tournament', 'team_name':'name',
            'tournament_name':'name', 'external':'football_externalmatchid',
            'link':'provider_data_providermatchlink'}
        a, b, c = m.query_sql(tables, ['ABC123'])
        self.assertIn('LIMIT 12001', a)
        self.assertIn('LIMIT 201', b)
        self.assertIn('LIMIT 201', c)
        self.assertIn('2026-10-12', a)
        self.assertIn('ABC123', b)

    def test_no_candidate(self):
        counts, details = m.classify_conflicts(['a'], {'a': []})
        self.assertEqual(counts['NO_NAME_CLOCK_CANDIDATE'],1)

    def test_single_alignment(self):
        choice = [{'temporal_alignment':'CLOCK_ALIGNS_2026-10-09', 'canonical_match_id':1}]
        counts, details = m.classify_conflicts(['a'], {'a':choice})
        self.assertEqual(counts['SINGLE_TEXT_CLOCK_CANDIDATE_2026-10-09'],1)
        self.assertEqual(details['a']['candidates'], choice)

    def test_ambiguity(self):
        choice = [
          {'temporal_alignment':'CLOCK_ALIGNS_2026-10-09'},
          {'temporal_alignment':'CLOCK_ALIGNS_2026-10-10'},
        ]
        counts, _ = m.classify_conflicts(['a'], {'a':choice})
        self.assertEqual(counts['AMBIGUOUS_MULTIPLE_CANDIDATES'],1)

if __name__ == '__main__': unittest.main()
