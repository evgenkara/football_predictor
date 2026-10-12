import os
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import p36_8_one_shot_window as m


class OneShotTests(unittest.TestCase):
    def test_next_windows_strict_before_cutoff(self):
        now = datetime(2026, 10, 11, 10, tzinfo=timezone.utc)
        raw = [{'match_id': 1, 'kickoff_utc': (now + timedelta(minutes=60)).isoformat(),
                'status': 'scheduled', 'tournament_id': 47, 'tournament': 'Test',
                'external_id': '1234'}]
        with patch.object(m.pilot.base, 'production_fixtures', return_value=raw), \
             patch.object(m.pilot, 'paths', return_value=(Path('/tmp/nonexistent_p36a'),Path('/tmp/nonexistent_p36b'))):
            events = m.scheduled_windows(now)
        self.assertEqual(len(events), 1)
        when, end, proposal = events[0]
        self.assertEqual(proposal['horizon'], 'T30')
        self.assertLess(when, end)
        self.assertLessEqual(when, now + timedelta(minutes=28))

    def test_no_due_no_http(self):
        with patch.object(m.pilot, 'prepare', return_value=({}, {}, [], [], {}, [], [])):
            item, _ = m.due_once()
        self.assertIsNone(item)

    def test_watch_expires_without_http(self):
        with patch.dict(os.environ, {'MAGICSCORE_P36_HTTP_OBSERVER': '1'}), \
             patch.object(m, 'due_once', return_value=(None, {})), \
             patch.object(m.time, 'monotonic', side_effect=[0.0, 61.0]), \
             patch.object(m.time, 'sleep') as sleep:
            self.assertEqual(m.watch(minutes=1, interval=60), 0)
            sleep.assert_not_called()

    def test_missing_observer_refuses_live(self):
        with patch.dict(os.environ, {'MAGICSCORE_P36_HTTP_OBSERVER': '0'}):
            with self.assertRaises(RuntimeError):
                m.watch(minutes=1, interval=60)

    def test_bad_ledger_denies_status(self):
        with patch.dict(os.environ, {'MAGICSCORE_P36_HTTP_OBSERVER': '1'}):
            with self.assertRaises(RuntimeError):
                m.independent_status({'ledger_status': 'LEDGER_MISSING'})


if __name__ == '__main__':
    unittest.main()
