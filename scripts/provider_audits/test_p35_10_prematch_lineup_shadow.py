import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch

import p35_10_prematch_lineup_shadow as p

NOW = datetime(2026, 10, 11, 0, 0, tzinfo=timezone.utc)


def candidate(mins=60):
    return {'canonical_match_id': 123, 'external_fixture_id': '1987654',
            'tournament_id': 874, 'tournament': 'Test',
            'kickoff_utc': (NOW + timedelta(minutes=mins)).isoformat(),
            'status': 'scheduled', 'minutes_to_kickoff': mins,
            'tier': 'POSTMATCH_HIGH_NOT_PREMATCH_VERIFIED', 'horizon': 'T60'}


class P3510Tests(unittest.TestCase):
    def test_horizons_fail_closed_before_and_after(self):
        x = candidate(60)
        self.assertEqual(p.validate_window(x, 'T60', NOW), 60)
        for t in (NOW + timedelta(minutes=11), NOW - timedelta(minutes=11),
                  NOW + timedelta(minutes=61)):
            with self.assertRaises(ValueError):
                p.validate_window(x, 'T60', t)

    def test_no_kickoff_or_bad_status(self):
        x = candidate()
        x['status'] = 'live'
        with self.assertRaises(ValueError):
            p.validate_window(x, 'T60', NOW)
        x['status'] = 'scheduled'
        with self.assertRaises(ValueError):
            p.validate_window(x, 'T60', NOW + timedelta(minutes=61))

    def test_parse_empty_missing_malformed(self):
        self.assertEqual(p.parse_lineup_payload({'response': []})['status'], 'EMPTY')
        self.assertEqual(p.parse_lineup_payload({})['status'], 'MALFORMED_RESPONSE')
        self.assertEqual(p.parse_lineup_payload(None)['status'], 'INVALID_PAYLOAD')
        self.assertEqual(p.parse_lineup_payload({'response': ['bad']})['status'], 'MALFORMED_RESPONSE')

    def test_api_errors_and_results_mismatch(self):
        self.assertEqual(p.parse_lineup_payload({'errors': {'rate_limit': 'exceeded'}, 'response': []})['status'], 'API_ERROR')
        self.assertEqual(p.parse_lineup_payload({'results': 2, 'response': []})['status'], 'INCONSISTENT_RESULTS')

    def test_identity_collision_rechecked(self):
        item = candidate()
        def raw(cid, eid):
            return {'match_id': cid, 'external_id': eid, 'kickoff_utc': item['kickoff_utc'],
                    'tournament_id': 874, 'tournament': 'Test', 'status': 'scheduled'}
        with patch.object(p.base, 'production_fixtures', return_value=[raw(123, '1987654'), raw(124, '1987654')]):
            with patch.object(p, 'utcnow', return_value=NOW):
                with self.assertRaises(ValueError):
                    p.confirm_identity_fresh(item)
        with patch.object(p.base, 'production_fixtures', return_value=[raw(123, '1987654')]):
            with patch.object(p, 'utcnow', return_value=NOW):
                p.confirm_identity_fresh(item)

    def test_full_requires_both_distinct_ids_and_exact_11(self):
        blocks = [{'team': {'id': 21}, 'startXI': list(range(11))},
                  {'team': {'id': 22}, 'startXI': list(range(11))}]
        self.assertEqual(p.parse_lineup_payload({'response': blocks})['status'],
                         'BOTH_XI11_UNVERIFIED_TEAM_MAPPING')
        blocks[1]['team']['id'] = 21
        self.assertEqual(p.parse_lineup_payload({'response': blocks})['status'], 'PARTIAL')
        blocks[1]['team']['id'] = 22
        blocks[1]['startXI'].append(11)
        self.assertEqual(p.parse_lineup_payload({'response': blocks})['status'], 'PARTIAL')

    def test_receipt_immutable(self):
        with TemporaryDirectory() as root:
            path = Path(root) / 'target' / 'receipt.json'
            p.write_once(path, {'a': [1, 2]})
            data = json.loads(path.read_text())
            self.assertEqual(data, {'a': [1, 2]})
            with self.assertRaises(FileExistsError):
                p.write_once(path, {'a': 'new'})
            self.assertEqual(json.loads(path.read_text()), {'a': [1, 2]})

    def test_balance_fail_closed_on_stale_or_weak(self):
        ledger = {'protected_balance': 516, 'ledger_remaining': 1117}
        with self.assertRaises(ValueError):
            p.provider_balance_gate(NOW, 900, (NOW-timedelta(minutes=11)).isoformat(), ledger)
        with self.assertRaises(ValueError):
            p.provider_balance_gate(NOW, 517, NOW.isoformat(), ledger)
        result = p.provider_balance_gate(NOW, 1117, NOW.isoformat(), ledger)
        self.assertEqual(result['protected_floor'], 516)
        self.assertEqual(result['provider_remaining_manually_confirmed'], 1117)

    def test_no_live_without_explicit_double_gate(self):
        class Args:
            confirm_live = False
            provider_remaining = None
            provider_checked_at = None
        with self.assertRaisesRegex(ValueError, 'NO HTTP'):
            p.live(Args())

    def test_digest_is_stable(self):
        self.assertEqual(p.digest({'b': 2, 'a': 1}), p.digest({'a': 1, 'b': 2}))
        self.assertNotEqual(p.digest({'a': 1}), p.digest({'a': 2}))

    def test_paths_safe(self):
        with TemporaryDirectory() as root:
            with patch.object(p, 'RUN_ROOT', Path(root)):
                attempt, receipt = p.paths(candidate())
                self.assertIn('123_1987654_T60', attempt.name)
                self.assertTrue(str(attempt).startswith(root))
                self.assertTrue(receipt.name.endswith('.receipt.json'))
        x = candidate()
        x['external_fixture_id'] = '../evil'
        with self.assertRaises(ValueError):
            p.paths(x)

    def test_policy_requires_real_shared_ledger_path(self):
        with patch.dict(os.environ, {'PROJECT': '/tmp/wrong',
                                     'API_FOOTBALL_QUOTA_LEDGER': '/tmp/evil',
                                     'API_FOOTBALL_QUOTA_BUDGETS': '{}'}):
            with self.assertRaises(ValueError):
                p.policy(NOW)

    def test_code_off_by_default(self):
        import inspect
        self.assertIn('use_cache=False', inspect.getsource(p.call_provider))
        self.assertIn('max_retries=0', inspect.getsource(p.call_provider))
        self.assertIn('before_request=before_transport', inspect.getsource(p.call_provider))
        self.assertIn("choices=('plan', 'commit')", inspect.getsource(p.main))


if __name__ == '__main__':
    unittest.main()
