import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from p36_11c_main_client_http_smoke import ledger_preflight, get_snapshot


class SmokeTests(unittest.TestCase):
    def setUp(self):
        self.limits = {'match_center': 650, 'odds': 600, 'odds_retry': 1800, 'odds_m20': 1200}
        self.ledger = {'day': '2026-10-11', 'remaining': 7200, 'used': {}}
    def check(self):
        return ledger_preflight(ledger=self.ledger, limits=self.limits, utc_day='2026-10-11')
    def test_normal_budget(self):
        self.assertEqual(self.check()['protected'], 4100)
    def test_day_mismatch(self):
        self.ledger['day'] = '2026-10-10'
        with self.assertRaisesRegex(RuntimeError, 'UTC day mismatch'): self.check()
    def test_hold_denied(self):
        self.ledger['quota_header_hold'] = {'day': '2026-10-11'}
        with self.assertRaisesRegex(RuntimeError, 'provider_header_anomaly'): self.check()
    def test_legacy_hold_not_active(self):
        self.ledger['quota_header_hold'] = {'day': '2026-10-10'}
        self.assertGreater(self.check()['remaining'], 0)
    def test_protected_reserve(self):
        self.ledger['remaining'] = 4100
        with self.assertRaisesRegex(RuntimeError, 'protected reserve'): self.check()
    def test_consumer_cap(self):
        self.ledger['used']['match_center'] = 650
        with self.assertRaisesRegex(RuntimeError, 'budget exhausted'): self.check()
    def test_odds_preserves_spent(self):
        self.ledger['used']['odds'] = 150
        self.assertEqual(self.check()['protected'], 3950)
    def test_invalid_budget(self):
        self.ledger['used']['odds_m20'] = 1201
        with self.assertRaisesRegex(RuntimeError, 'odds budget invalid'): self.check()
    def test_snapshot_only_gz(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); day=root/'2026-10-11'; day.mkdir()
            (day/'a.json.gz').write_bytes(b'abc')
            (day/'other.txt').write_bytes(b'text')
            self.assertEqual(len(get_snapshot(root)), 1)

if __name__ == '__main__': unittest.main()
