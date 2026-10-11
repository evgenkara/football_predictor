"""Pure tests for the offline P27 frozen research pack; no Django/network."""
from __future__ import annotations
import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import lfa_p27_freeze_raw_stage as mod


def pkt(i=1):
    raw = {'success': True, 'data': {'match_id': f'id_{i}', 'stats': []}}
    receipt = {'payload': raw, 'payload_sha256': mod.p20sha(raw),
               'fetched_at_utc': '2026-10-10T11:00:00+00:00', 'error': None}
    target = {'external_id': f'id_{i}', 'canonical_id': i, 'api_fixture_id': 100 + i}
    row = {'lfa_external_id': f'id_{i}', 'canonical_id_research_hint': i,
           'wave': 'P20', 'sources': {'API': {'payload_sha256': 'a' * 64}}}
    return mod.packet(row, target, receipt, mod.VERSION, {}, {})


class P27Tests(unittest.TestCase):
    def test_packet_is_provenance_preserving(self):
        x = pkt()
        self.assertTrue(mod.validate_packet(x))
        self.assertEqual(x['content_sha256'], mod.p20sha(x['payload']))
        self.assertEqual(x['metadata']['identity_gate'], 'VALID_RESEARCH_PAIR_NOT_SAFE')
        self.assertFalse(x['metadata']['production_safe'])
        self.assertNotIn('match_id', x)  # never creates canonical FK

    def test_preserve_receipt_bytes_as_payload_object(self):
        x = pkt()
        self.assertEqual(x['payload']['data']['match_id'], 'id_1')

    def test_hash_rejects_mutated_body(self):
        x = pkt()
        x['payload']['data']['stats'].append(1)
        with self.assertRaises(SystemExit): mod.validate_packet(x)

    def test_reject_safe_promotion(self):
        x = pkt()
        x['metadata']['production_safe'] = True
        with self.assertRaises(SystemExit): mod.validate_packet(x)

    def test_reject_missing_timezone(self):
        x = pkt()
        x['fetched_at_utc'] = '2026-10-10 11:00:00'
        with self.assertRaises(SystemExit): mod.validate_packet(x)

    def test_duplicate_identity_guard(self):
        with self.assertRaises(SystemExit): mod.stage_bytes([pkt(1)]*20)

    def test_stage_exact_20(self):
        sample = [pkt(i) for i in range(20)]
        blob = mod.stage_bytes(sample)
        self.assertEqual(len(blob.splitlines()), 20)
        self.assertEqual(json.loads(blob.splitlines()[4])['external_match_id'], 'id_4')

    def test_quarantine_zero_xg(self):
        raw = {'payload': pkt()['payload'], 'payload_sha256': mod.p20sha(pkt()['payload']),
               'fetched_at_utc': '2026-10-10T11:00:00+00:00'}
        row = {'lfa_external_id': 'id_1', 'canonical_id_research_hint': 1,
               'wave': 'P20', 'sources': {'API': {'payload_sha256': 'a'*64}}}
        target = {'external_id':'id_1','canonical_id':1,'api_fixture_id':2}
        x = mod.packet(row, target, raw, mod.VERSION, {}, {'xg': {
            'reason':'XG_ZERO_ZERO_PLACEHOLDER_POSSIBLE'}})
        self.assertTrue(x['metadata']['xg_zero_pair_quarantine'])

    def test_hash_is_deterministic(self):
        x = pkt()
        self.assertEqual(mod.hexdigest(mod.json_bytes(x)), mod.hexdigest(mod.json_bytes(x)))

    def test_atomic_no_replace(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/'f'
            mod.create_immutable(path,b'first')
            with self.assertRaises(FileExistsError): mod.create_immutable(path,b'second')
            self.assertEqual(path.read_bytes(), b'first')

    def test_missing_timestamp_throws(self):
        self.assertRaises(SystemExit, mod.aware_utc, 'invalid')


if __name__ == '__main__': unittest.main()
