import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import json

import p35_8_lineup_shadow_preflight as p

NOW = datetime(2026, 10, 11, 0, 10, tzinfo=timezone.utc)


def item(cid=1, external='123', minutes=60, tid=874, status='scheduled'):
    return {'match_id': cid, 'external_id': external,
            'kickoff_utc': (NOW + timedelta(minutes=minutes)).isoformat(),
            'tournament_id': tid, 'tournament': 'Sample', 'status': status}


class TestP358(unittest.TestCase):
    def test_windows_boundaries(self):
        self.assertEqual(p.horizon_for(20), 'T30')
        self.assertEqual(p.horizon_for(39.99), 'T30')
        self.assertEqual(p.horizon_for(50), 'T60')
        self.assertEqual(p.horizon_for(80), 'T90')
        self.assertIsNone(p.horizon_for(100))
        self.assertIsNone(p.horizon_for(15))
        self.assertIsNone(p.horizon_for(-1))

    def test_utc_conversion_requires_timezone(self):
        self.assertEqual(p.as_utc('2026-10-11T03:00:00+03:00'), datetime(2026, 10, 11, tzinfo=timezone.utc))
        with self.assertRaises(ValueError):
            p.as_utc('2026-10-11T00:00:00')

    def test_strict_scheduled_and_id(self):
        yes, rej = p.validate_fixtures([item(), item(2, 'not_numeric'), item(3,'333',status='finished'), item(4,'444',minutes=-2)], NOW)
        self.assertEqual(len(yes), 1)
        self.assertEqual(rej['INVALID_ID'], 1)
        self.assertEqual(rej['NOT_EXPLICITLY_SCHEDULED_finished'], 1)

    def test_dedup_and_external_collision(self):
        yes, rej = p.validate_fixtures([item(), item(), item(3,'123')], NOW)
        self.assertEqual(yes, [])
        self.assertEqual(rej['DUPLICATE_CANONICAL_ID'], 1)
        self.assertEqual(rej['SHARED_EXTERNAL_ID'], 1)

    def test_cap_per_tournament_and_total(self):
        candidates = [item(i, str(100+i), 60, i%2 + 1000) for i in range(1, 12)]
        yes, _ = p.validate_fixtures(candidates, NOW)
        picks, all_due = p.select_due(yes)
        self.assertEqual(len(all_due), 11)
        self.assertEqual(len(picks), 4)
        from collections import Counter
        self.assertTrue(all(x <= 2 for x in Counter(y['tournament_id'] for y in picks).values()))

    def test_shadow_budget_headroom(self):
        limits = {'recent': 400, 'predictions': 1000, 'injuries': 1200,
                  'odds': 600, 'odds_retry': 1800, 'odds_m20': 1200,
                  'historical': 0, 'historical_repair': 100, 'match_center': 500}
        x = p.quota_preview(None, limits, NOW)
        self.assertEqual(x['configured_budget_total'], 6800)
        self.assertEqual(x['budget_after_shadow_proposal'], 6840)
        self.assertEqual(x['possible_shadow_requests_by_ledger'], 0)

    def test_stale_ledger_closed(self):
        with TemporaryDirectory() as d:
            f = Path(d)/'quota.json'
            f.write_text(json.dumps({'day': '2026-10-10','remaining': 6000,'used': {}}))
            x = p.quota_preview(f, {'odds': 600}, NOW)
            self.assertEqual(x['ledger_status'], 'LEDGER_DAY_NOT_CURRENT')
            self.assertEqual(x['possible_shadow_requests_by_ledger'], 0)

    def test_ledger_odds_protection(self):
        with TemporaryDirectory() as d:
            f=Path(d)/'quota.json'
            f.write_text(json.dumps({'day': '2026-10-11', 'remaining': 1000, 'used': {}}))
            x=p.quota_preview(f, {'odds': 600, 'odds_retry': 1800, 'odds_m20': 1200}, NOW)
            self.assertEqual(x['protected_balance'], 4100)
            self.assertEqual(x['possible_shadow_requests_by_ledger'], 0)

    def test_malformed_ledger_denied(self):
        with TemporaryDirectory() as d:
            f=Path(d)/'quota.json'
            f.write_text(json.dumps({'day': '2026-10-11', 'remaining': '2500', 'used': {}}))
            with self.assertRaises(ValueError):
                p.quota_preview(f, {'odds': 600}, NOW)

    def test_no_transport_in_module(self):
        import inspect
        src = inspect.getsource(p)
        self.assertNotIn('requests.get(', src)
        self.assertNotIn('ApiFootballClient(', src)
        self.assertNotIn('charge(', src)


if __name__ == '__main__':
    unittest.main()
