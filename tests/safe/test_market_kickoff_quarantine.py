"""ML-007A4 strict quarantine using synthetic SQL results only."""
import copy
import csv
import json
import socket
import unittest
from datetime import timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from predictions.services import market_target_population as p
from predictions.services import market_provenance_forensics as f
from predictions.services.market_score_source import development_kickoff, resolve_market_score
from predictions.services.market_targets import market_targets
from tests.safe import test_market_target_population as population_tests


class QuarantineTests(unittest.TestCase):
    def setUp(self):
        self.harness = population_tests.PopulationTests()
        self.harness.setUp()
        self.addCleanup(self.harness.doCleanups)
        self.network = patch.object(socket.socket, 'connect', side_effect=AssertionError('No network'))
        self.network.start()
        self.addCleanup(self.network.stop)

    def fetch(self, change=None, seconds=-3600, mid=1, kickoff='2024-10-27T01:30:00+00:00'):
        feature = development_kickoff(kickoff)
        identity = dict(match_id=mid, kickoff=feature, tournament_id='1', external_id=str(mid))
        payload = self.harness.fixture('normal_ft', 2024, mid)['payload']
        payload['response'][0]['fixture']['date'] = (feature + timedelta(seconds=seconds)).isoformat()
        if change == 'fixture_id':
            payload['response'][0]['fixture']['id'] = mid + 99
        if change in ('parameter_id', 'missing_parameters'):
            payload['parameters'] = {'id': '999'} if change == 'parameter_id' else {}
        if change == 'invalid_envelope':
            payload['errors'] = ['unresolved']
        queries = []

        class Connection:
            def execute(inner, sql, params):
                queries.append(sql)
                self.assertTrue(sql.startswith('SELECT'))
                if 'FROM football_match ' in sql:
                    stamp = feature + timedelta(seconds=1) if change == 'canonical_second' else feature
                    return [(mid + 1 if change == 'canonical_match' else mid,
                             stamp.astimezone(ZoneInfo('Europe/Kiev')), 2 if change == 'tournament' else 1)]
                if 'football_externalmatchid' in sql:
                    rows = [(mid, str(mid))]
                    if change == 'duplicate_mapping' or (change == 'reverse_mapping' and 'external_id = %s' in sql):
                        rows += [(mid + 1, str(mid))] if change == 'reverse_mapping' else [(mid, str(mid + 1))]
                    return rows
                if 'jsonb_array_elements' in sql:
                    self.assertIn("'{parameters,id}'", sql)
                    self.assertNotIn('start_timestamp', sql)  # cannot hide an alternate attachment by period
                    if change == 'wrong_attachment':
                        return [(mid, mid + 1)]
                    return [(mid, mid), (mid + 1, mid + 1)] if change == 'alternate_raw' else [(mid, mid)]
                if 'jsonb_array_length' in sql:
                    rows = [(mid, mid, feature, payload['response'][0]['fixture']['date'], 1)]
                    if change == 'wrong_attachment':
                        return []
                    return rows * 2 if change == 'duplicate_raw' else rows
                return [(mid, payload)]

        source = p.PostgresSource()
        source.connection = Connection()
        before = copy.deepcopy(payload)
        item = source.fetch([identity])[mid]
        self.assertEqual(payload, before, 'Raw payload must remain unchanged')
        return identity, item, queries

    def assert_empty(self, row):
        self.assertEqual(row['market_target_eligible'], 0)
        self.assertEqual(row['regulation_score_available'], 0)
        self.assertEqual(row['eligibility'], 'UNAVAILABLE')
        for name in (*p.LABELS.values(), 'regulation_home_goals', 'regulation_away_goals'):
            self.assertIsNone(row[name])

    def test_exact_mismatch_quarantined_only_after_identity_proof(self):
        for seconds in (-3600, -1, 1, 3600):
            with self.subTest(seconds=seconds):
                identity, item, queries = self.fetch(seconds=seconds)
                with patch.object(p, 'market_targets', side_effect=AssertionError('No target derivation')):
                    row, reasons, _ = p.resolve_row(identity, item)
                self.assertEqual(reasons, [p.QUARANTINE_REASON])
                self.assertFalse(set(reasons) & p.BLOCKING_REASONS)
                self.assert_empty(row)
                self.assertEqual(len(row['source_payload_sha256']), 64)
                self.assertEqual(row['match_id'], identity['match_id'])
                self.assertEqual(row['kickoff'], identity['kickoff'].isoformat())
                self.assertEqual(len(queries), 6)
                # Without DB identity evidence the adapter must remain blocking.
                source = resolve_market_score(canonical_match_id=1, provider_external_id='1',
                    kickoff=identity['kickoff'], raw_source_id=1, payload=item['payload'])
                self.assertEqual(source.reasons, ('KICKOFF_MISMATCH',))
                self.assertFalse(market_targets(source)['available'])
                self.assertTrue(all(v is None for v in market_targets(source)['targets'].values()))

    def test_identity_defects_never_quarantined(self):
        for change, reason in (
            ('canonical_second', 'CANONICAL_IDENTITY_MISMATCH'),
            ('canonical_match', 'MISSING_CANONICAL_IDENTITY'),
            ('tournament', 'CANONICAL_IDENTITY_MISMATCH'),
            ('fixture_id', 'FIXTURE_ID_MISMATCH'), ('parameter_id', 'FIXTURE_ID_MISMATCH'),
            ('missing_parameters', 'FIXTURE_ID_MISMATCH'),
            ('invalid_envelope', 'KICKOFF_MISMATCH'),
            ('duplicate_mapping', 'DUPLICATE_EXTERNAL_IDENTITY'),
            ('reverse_mapping', 'DUPLICATE_EXTERNAL_IDENTITY'),
            ('duplicate_raw', 'DUPLICATE_RAW_FIXTURE'), ('alternate_raw', 'DUPLICATE_RAW_FIXTURE')):
            with self.subTest(change=change):
                identity, item, _ = self.fetch(change)
                row, reasons, _ = p.resolve_row(identity, item)
                self.assertEqual(reasons, [reason])
                self.assertIn(reason, p.BLOCKING_REASONS)
                self.assert_empty(row)

    def test_wrong_raw_attachment_withholds_target(self):
        identity, item, _ = self.fetch('wrong_attachment')
        row, reasons, _ = p.resolve_row(identity, item)
        self.assertEqual(reasons, ['RAW_SOURCE_IDENTITY_MISMATCH'])
        self.assertIn(reasons[0], p.BLOCKING_REASONS)
        self.assert_empty(row)

    def test_unresolved_source_cannot_emit_even_if_target_adapter_regresses(self):
        identity, item, _ = self.fetch()
        item.pop('reason')  # exercise the pure resolver's hard mismatch path
        with patch.object(p, 'market_targets', return_value={
                'available': True, 'reason': [], 'targets': dict.fromkeys(p.MARKETS, 1)}):
            row, reasons, _ = p.resolve_row(identity, item)
        self.assertEqual(reasons, ['TARGET_EMITTED_WITH_UNRESOLVED_PROVENANCE'])
        self.assertIn(reasons[0], p.BLOCKING_REASONS)
        self.assert_empty(row)

    def test_population_preserved_all_markets_ready_and_separate_accounting(self):
        h = self.harness
        high = copy.deepcopy(h.cases['normal_ft'])
        high['response'][0]['goals'] = {'home': 4, 'away': 4}
        high['response'][0]['score']['fulltime'] = {'home': 4, 'away': 4}
        h.cases['high'] = high
        original = h.fixture

        def fixture(case, year, mid):
            if case == 'quarantine':
                return self.fetch(mid=mid, kickoff=f'{year}-06-01T15:00:00+00:00')[1]
            if case == 'hard':
                return self.fetch('canonical_second', mid=mid, kickoff=f'{year}-06-01T15:00:00+00:00')[1]
            return original(case, year, mid)

        h.fixture = fixture
        cases = [(y, c) for y in range(2020, 2025) for c in ('high', 'zero_zero')]
        cases += [(2024, c) for c in ('quarantine',) * 3 + ('aet_unverified', 'pen_unverified', 'inconsistent')]
        report = h.run_audit(cases)
        self.assertEqual(report['overall_verdict'], 'READY_FOR_MULTI_MARKET_BASELINES')
        for target in report['targets'].values():
            self.assertEqual(target['verdict'], 'READY_FOR_DEVELOPMENT_MODELING')
            self.assertEqual(target['eligible'], 10)
        self.assertEqual(report['population']['feature_rows'], 16)
        self.assertEqual(report['population']['sidecar_rows'], 16)
        self.assertTrue(report['population']['identity_equal'])
        self.assertEqual(report['population']['feature_match_ids_sha256'], report['population']['sidecar_match_ids_sha256'])
        self.assertEqual(report['hard_provenance_blockers'], {})
        self.assertEqual(report['quarantined_provenance_unavailable'], {p.QUARANTINE_REASON: 3})
        self.assertEqual(report['semantic_unavailable']['UNVERIFIED_AET_PEN_FULLTIME_CONTRACT'], 2)
        self.assertNotIn(p.QUARANTINE_REASON, report['semantic_unavailable'])
        self.assertEqual(report['safety'], dict(holdout_2025='UNTOUCHED', db_writes=0,
            external_api_requests=0, model_fits=0, probability_generation=0))
        with (h.root / 'a.targets.csv').open() as stream:
            rows = list(csv.DictReader(stream))
        for row in rows[10:]:
            self.assertEqual(row['market_target_eligible'], '0')
            self.assertTrue(all(row[key] == '' for key in p.LABELS.values()))
        forensic = f.build_report(h.root/'a.csv', h.root/'a.targets.csv', h.root/'a.audit.json')
        self.assertEqual(forensic['warnings']['quarantined_provenance_unavailable'], {p.QUARANTINE_REASON: 3})
        self.assertNotIn(p.QUARANTINE_REASON, forensic['warnings']['semantic_unavailable_reasons'])
        json.dumps(report, allow_nan=False)
        blocked = h.run_audit(cases + [(2024, 'hard')], suffix='blocked')
        self.assertEqual(blocked['overall_verdict'], 'BLOCKED')
        self.assertEqual(blocked['hard_provenance_blockers'], {'CANONICAL_IDENTITY_MISMATCH': 1})


if __name__ == '__main__':
    unittest.main()
