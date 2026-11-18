"""Offline gates: no Django database, provider HTTP or VPS required."""
import importlib.util
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def mod(name, relative):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    obj = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(obj)
    return obj


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.sel = mod('historical_raw_delivery', 'predictions/services/historical_raw_delivery.py')
        self.state = mod('historical_raw_state', 'scripts/magicscore_historical_raw_state.py')

    def test_prefix_never_skips_next_match(self):
        rows = [(11, 100), (12, 100), (13, 101), (14, 101), (15, 102)]
        self.assertEqual(self.sel.take_prefix(rows, 0, 2), ([100, 101], 14, 4))
        self.assertEqual(self.sel.take_prefix(rows[4:], 14, 2), ([102], 15, 1))

    def test_invalid_or_unordered_cursor_rejected(self):
        with self.assertRaises(ValueError):
            self.sel.take_prefix([(9, 2), (9, 3)], 0, 3)
        with self.assertRaises(ValueError):
            self.sel.take_prefix([(1, 2)], 1, 3)
        with self.assertRaises(ValueError):
            self.sel.take_prefix([], -1, 3)

    def test_guard_rejects_unrelated_live_and_prediction(self):
        packet = {'schema_version': 5, 'kind': 'live_delta_v1', 'sections': {
            'football.Match': {'rows': [{'id': 7}]},
            'football.RawMatchData': {'rows': [{'match_id': 7, 'data_type': 'event'}]},
            'football.TournamentStandings': {'rows': []}, 'web.LiveClock': {'rows': []},
            'predictions.OfficialPick': {'rows': []},
        }}
        self.assertTrue(self.sel.guard_packet(packet, [7]))
        packet['sections']['web.LiveClock']['rows'].append({'match_id': 7})
        with self.assertRaises(ValueError):
            self.sel.guard_packet(packet, [7])

    def test_exporter_strips_volatile_sections_before_guard(self):
        source = (ROOT / "predictions/management/commands/export_magicscore_historical_raw.py").read_text()
        marker = 'for label in ("football.TournamentStandings", "web.LiveClock"):'
        self.assertIn(marker, source)
        body = source[source.index(marker):]
        self.assertLess(body.index('section["rows"] = []'),
                        body.index("guard_packet(packet, ids)"))

    def test_guard_rejects_nonempty_prediction(self):
        packet = {'schema_version': 5, 'kind': 'live_delta_v1', 'sections': {
            'football.Match': {'rows': [{'id': 7}]},
            'football.RawMatchData': {'rows': [{'match_id': 7, 'data_type': 'event'}]},
            'football.TournamentStandings': {'rows': []}, 'web.LiveClock': {'rows': []},
            'predictions.OfficialPick': {'rows': [{'id': 18}]},
        }}
        with self.assertRaises(ValueError):
            self.sel.guard_packet(packet, [7])

    def test_only_nonempty_raw(self):
        self.assertEqual(len(self.sel.only_nonempty_response([
            {'data': {'response': []}}, {'data': None}, {'data': {'response': [0]}},
        ])), 1)

    def test_ack_requires_fresh_log_and_matching_payload(self):
        state = self.state.load(Path('/path/not-existing'), 'archive')
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'payload'
            p.write_bytes(b'valid')
            meta = {'version': 1, 'lane': 'archive', 'from': 0, 'through': 12,
                    'ids': [1], 'raw_rows': 4, 'eof': False,
                    'packet_sha256': hashlib.sha256(b'valid').hexdigest()}
            line = ('CONTROL_REMOTE_LOG started=100 mtime=100 before=' + '1'*64 +
                    ' after=' + '2'*64 + '\n' + self.state.ACK)
            result = self.state.confirm(meta, p, line, state)
            self.assertEqual(result['cursor'], 12)
            self.assertEqual(result['acked_batches'], 1)
            self.assertEqual(result['acked_rows'], 4)
            for invalid in (line.replace('mtime=100', 'mtime=99'),
                            line.replace('after='+'2'*64, 'after='+'1'*64),
                            line.replace(self.state.ACK, 'PRODUCT_SYNC_ACK schema=6 kind=archive result=success')):
                with self.assertRaises(ValueError):
                    self.state.confirm(meta, p, invalid, state)
            meta['packet_sha256'] = 'a'*64
            with self.assertRaises(ValueError):
                self.state.confirm(meta, p, line, state)

    def test_atomic_checkpoint_is_independent_for_lanes(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'state.json'
            v = self.state.load(p, 'recent')
            v['cursor'] = 55
            self.state.write_atomic(p, v)
            self.assertEqual(self.state.load(p, 'recent')['cursor'], 55)
            with self.assertRaises(ValueError):
                self.state.load(p, 'archive')
            self.assertEqual(p.stat().st_mode & 0o777, 0o600)


if __name__ == '__main__':
    unittest.main()
