import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import json

import lfa_p33_offline_preflight as p


class TestP33Offline(unittest.TestCase):
    def test_status_nested(self):
        self.assertEqual(p.status_code({'status': {'status': 'scheduled'}}), 'scheduled')
        self.assertEqual(p.status_code({'status': {'code': 'NS'}}), 'ns')

    def test_prevent_unknown_status(self):
        self.assertNotIn('UNKNOWN', p.SCHEDULED)
        self.assertNotIn('finished', p.SCHEDULED)

    def test_identity(self):
        self.assertEqual(p.text_id(None), '')
        self.assertEqual(p.text_id(' a '), 'a')

    @staticmethod
    def fixture(mid, day, kickoff, league_id='42', country='Brazil', status='scheduled'):
        return {'id': mid, 'kickoff': kickoff, 'home': {'id': f'h{mid}', 'name': 'Home'},
                'away': {'id': f'a{mid}', 'name': 'Away'}, 'league': {
                    'id': league_id, 'name': 'League', 'country': country},
                'status': {'status': status}}

    def load_inventory(self, rows_by_day, now):
        with TemporaryDirectory() as td:
            for i, (day, rows) in enumerate(rows_by_day):
                (Path(td) / f'{i:02}_matches.json').write_text(json.dumps({
                    'data': {'timezone': 'UTC', 'date': day, 'matches': rows}}))
            def parse_time(s):
                return datetime.fromisoformat(s).replace(tzinfo=timezone.utc)
            return p.calendar_inventory(td, parse_time, lambda m: False, now)

    def test_candidates_not_retroactive(self):
        now = datetime(2026, 10, 10, 22, tzinfo=timezone.utc)
        rows = [self.fixture('old', '2026-10-11', '01:00'),
                self.fixture('new', '2026-10-11', '08:00'),
                self.fixture('bad', '2026-10-11', '09:00', status='finished')]
        x = self.load_inventory([('2026-10-11', rows)], now)
        self.assertEqual([r['lfa_id'] for r in x['provisional_candidates']], ['new'])

    def test_conflicting_id_removed_from_candidates(self):
        now = datetime(2026, 10, 10, 20, tzinfo=timezone.utc)
        a = self.fixture('same', '2026-10-11', '08:00')
        b = self.fixture('same', '2026-10-12', '08:00')
        out = self.load_inventory([('2026-10-11', [a]), ('2026-10-12', [b])], now)
        self.assertEqual(out['conflicting_id_count'], 1)
        self.assertEqual(len(out['provisional_candidates']), 0)

    def test_exact_duplicate_not_conflict(self):
        now = datetime(2026, 10, 10, 20, tzinfo=timezone.utc)
        a = self.fixture('one', '2026-10-11', '08:00')
        x = self.load_inventory([('2026-10-11', [a]), ('2026-10-11', [a])], now)
        self.assertEqual(x['conflicting_id_count'], 0)
        self.assertEqual(len(x['provisional_candidates']), 1)

    def test_no_fixture_id_not_candidate(self):
        now = datetime(2026, 10, 10, 20, tzinfo=timezone.utc)
        a = self.fixture(None, '2026-10-11', '08:00')
        x = self.load_inventory([('2026-10-11', [a])], now)
        self.assertEqual(x['unique_matches'], 0)
        self.assertEqual(x['missing_or_duplicate']['identity_missing'], 1)


if __name__ == '__main__':
    unittest.main()
