import hashlib
import json
import unittest
from copy import deepcopy
from datetime import datetime, timezone

import p36_8_shadow_http_verify as m


class TestP368(unittest.TestCase):
    def sample(self):
        target = {'external_fixture_id': '1492408', 'canonical_match_id': 1508171,
                  'horizon': 'T60', 'kickoff_utc': '2026-10-11T00:00:00+00:00'}
        payload = {'response': [{'team': {'id': 452}, 'startXI': [{}] * 11},
                                {'team': {'id': 449}, 'startXI': [{}] * 11}],
                   'results': 2, 'errors': []}
        body = json.dumps(payload).encode()
        attempt_bytes = json.dumps({'started_at_utc': '2026-10-10T22:54:00+00:00'}).encode()
        hr = {'request': {'method': 'GET', 'endpoint': 'fixtures/lineups',
                          'parameters': {'fixture': '1492408'}},
              'observed_at_utc': '2026-10-10T22:55:00+00:00',
              'http_status': 200,
              'body_sha256': hashlib.sha256(body).hexdigest()}
        receipt = {'target': target,
                   'attempt_sha256': hashlib.sha256(attempt_bytes).hexdigest(),
                   'payload': payload, 'payload_sha256': m.lineup.digest(payload),
                   'lineup_summary': m.lineup.parse_lineup_payload(payload),
                   'completed_at_utc': '2026-10-10T22:55:20+00:00',
                   'causality': 'PRE_KICKOFF',
                   'causal_for_requested_cutoff': True}
        return hr, body, receipt, attempt_bytes

    def test_valid_pair(self):
        x = m.pair_receipt(*self.sample())
        self.assertTrue(x['causal_for_requested_cutoff'])
        self.assertEqual(x['xi_counts'], [11, 11])

    def test_wrong_fixture(self):
        hr, body, rec, attempt = self.sample()
        hr['request']['parameters']['fixture'] = '999'
        with self.assertRaisesRegex(ValueError, 'Fixture'):
            m.pair_receipt(hr, body, rec, attempt)

    def test_wrong_body(self):
        hr, body, rec, attempt = self.sample()
        with self.assertRaisesRegex(ValueError, 'payload'):
            m.pair_receipt(hr, b'{}', rec, attempt)

    def test_wrong_cutoff(self):
        hr, body, rec, attempt = self.sample()
        rec['completed_at_utc'] = '2026-10-10T23:00:01+00:00'
        with self.assertRaisesRegex(ValueError, 'Cutoff'):
            m.pair_receipt(hr, body, rec, attempt)

    def test_observed_after_completion(self):
        hr, body, rec, attempt = self.sample()
        hr['observed_at_utc'] = '2026-10-10T22:55:21+00:00'
        with self.assertRaisesRegex(ValueError, 'outside'):
            m.pair_receipt(hr, body, rec, attempt)

    def test_attempt_tampered(self):
        hr, body, rec, attempt = self.sample()
        with self.assertRaisesRegex(ValueError, 'Attempt hash'):
            m.pair_receipt(hr, body, rec, attempt + b' ')

if __name__ == '__main__':
    unittest.main()
