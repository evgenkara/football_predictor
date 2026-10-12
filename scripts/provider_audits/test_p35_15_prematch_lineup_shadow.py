"""Pure offline regression tests for P35.15 strict causal horizon collector."""
import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import p35_15_prematch_lineup_shadow as mod


class P3515Tests(unittest.TestCase):
    now = datetime(2026, 10, 11, 8, 0, tzinfo=timezone.utc)

    def item(self, label, minutes, cid=11, league=47, tier='POSTMATCH_HIGH_NOT_PREMATCH_VERIFIED'):
        return {
            'canonical_match_id': cid,
            'external_fixture_id': str(1000 + cid),
            'tournament_id': league,
            'tournament': 'test',
            'kickoff_utc': (self.now + timedelta(minutes=minutes)).isoformat(),
            'status': 'scheduled',
            'minutes_to_kickoff': minutes,
            'tier': tier,
            'horizon': label,
        }

    def test_strict_pre_cutoff_t60_accepts_with_margin(self):
        self.assertAlmostEqual(mod.validate_window(self.item('T60', 65), 'T60', self.now), 65)

    def test_strict_pre_cutoff_t60_rejects_t_minus_59(self):
        with self.assertRaisesRegex(ValueError, 'Too late for T60 causal cutoff'):
            mod.validate_window(self.item('T60', 59), 'T60', self.now)

    def test_strict_pre_cutoff_t30_rejects_original_t_minus_23(self):
        with self.assertRaisesRegex(ValueError, 'Too late for T30 causal cutoff'):
            mod.validate_window(self.item('T30', 23.04), 'T30', self.now)

    def test_strict_pre_cutoff_t90_rejects_t_minus_91(self):
        with self.assertRaisesRegex(ValueError, 'Too late for T90 causal cutoff'):
            mod.validate_window(self.item('T90', 91), 'T90', self.now)

    def test_picks_requested_horizon_only(self):
        all_items = [
            self.item('T30', 35, 10),
            self.item('T60', 65, 11),
            self.item('T60', 56, 12),
            self.item('T90', 95, 13),
        ]
        with patch.object(mod, 'policy', return_value=({}, {'ledger_status':'test'})), \
             patch.object(mod.base, 'production_fixtures', return_value=all_items), \
             patch.object(mod.base, 'validate_fixtures', return_value=(all_items, {})), \
             patch.object(mod.base, 'select_due', return_value=(all_items, all_items)):
            _, _, _, _, _, due, picks = mod.prepare(self.now, requested_horizon='T60')
        self.assertEqual([x['canonical_match_id'] for x in due], [11])
        self.assertEqual([x['canonical_match_id'] for x in picks], [11])

    def test_default_prioritizes_t90_before_t60_before_t30(self):
        all_items = [self.item('T30',35,1,41), self.item('T60',65,2,47), self.item('T90',95,3,361)]
        with patch.object(mod, 'policy', return_value=({}, {})), \
             patch.object(mod.base, 'production_fixtures', return_value=all_items), \
             patch.object(mod.base, 'validate_fixtures', return_value=(all_items, {})), \
             patch.object(mod.base, 'select_due', return_value=(all_items, all_items)):
            *_, picks = mod.prepare(self.now)
        self.assertEqual([x['horizon'] for x in picks], ['T90','T60','T30'])

    def test_same_immutable_path_as_p3510(self):
        import p35_10_prematch_lineup_shadow as old
        item=self.item('T60',65)
        self.assertEqual(mod.paths(item), old.paths(item))
        self.assertEqual(mod.RUN_ROOT, old.RUN_ROOT)

    def test_no_live_without_explicit_gate(self):
        from types import SimpleNamespace
        with self.assertRaisesRegex(ValueError, 'NO HTTP'):
            mod.live(SimpleNamespace(confirm_live=False, provider_remaining=None, provider_checked_at=None, horizon='T60'))

    def test_request_safety_guards_preserved(self):
        from inspect import getsource
        src=getsource(mod.call_provider)
        self.assertIn('use_cache=False', src)
        self.assertIn('before_request=before_transport',src)
        self.assertIn('max_retries=0',src)
        live_src=getsource(mod.live)
        self.assertIn('write_once(attempt_path', live_src)
        self.assertIn('with commit_lock()', live_src)
        self.assertIn("CONSUMER",live_src)

if __name__=='__main__':
    unittest.main()
