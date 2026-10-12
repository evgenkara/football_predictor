import tempfile
import unittest
from pathlib import Path
from lfa_p19_paired_cohort_plan import sha, spread_select, safe_create, stratum


class P19UnitTests(unittest.TestCase):
    def _make(self, i, bucket='P10_ORIGINAL', complete=False, league=None):
        return {'external_id': f'external-{i:04d}', 'canonical_id': i,
                'research_bucket': bucket, 'league_key': str(league if league is not None else i//2),
                'api_raw_core': complete}

    def test_deterministic(self):
        rows = [self._make(i, complete=bool(i%2), bucket=('P10_ORIGINAL' if i%3 else 'P13_ALIAS'))
                for i in range(100)]
        a, b = spread_select(rows), spread_select(rows[::-1])
        self.assertEqual([x['external_id'] for x in a], [x['external_id'] for x in b])

    def test_no_league_above_cap(self):
        rows = [self._make(i, league=1) for i in range(40)]
        self.assertLessEqual(len(spread_select(rows)), 3)

    def test_distinct_and_max(self):
        rows = [self._make(i) for i in range(100)]
        chosen = spread_select(rows)
        self.assertEqual(len(chosen), 48)
        self.assertEqual(len(set(x['external_id'] for x in chosen)), 48)

    def test_balances_when_available(self):
        rows = [self._make(i, complete=i%2==0) for i in range(100)]
        chosen = spread_select(rows)
        counts = {s:sum(stratum(x)==s for x in chosen) for s in ('API_CORE','API_GAP')}
        self.assertGreater(counts['API_CORE'], 0)
        self.assertGreater(counts['API_GAP'], 0)

    def test_freeze_and_tamper(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'manifest.json'
            x = {'targets':[{'id': 1}], 'cohort_sha256':sha([{'id':1}])}
            self.assertEqual(safe_create(path,x),x)
            self.assertEqual(safe_create(path,{'ignored':True}),x)
            bad = dict(x, cohort_sha256='wrong')
            path.write_text(__import__('json').dumps(bad))
            with self.assertRaises(SystemExit): safe_create(path,{})


if __name__ == '__main__':
    unittest.main()
