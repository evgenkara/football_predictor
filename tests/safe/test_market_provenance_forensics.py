"""ML-007A3 deterministic metadata-only tests; no live database/network/training."""
import ast
import copy
import json
import socket
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from predictions.services import market_provenance_forensics as f
from predictions.services import market_target_population as p
from predictions.services.market_score_source import development_kickoff
from tests.safe import test_market_target_population as population_tests


class ForensicsTests(unittest.TestCase):
    def row(self):
        return dict(feature_match_id=1, canonical_match_id=1,
            feature_kickoff='2024-10-27T00:30:00+00:00', canonical_kickoff='2024-10-27T03:30:00+03:00',
            feature_tournament_id='4', canonical_tournament_id=4, api_football_external_fixture_id='101',
            external_match_id_linkage=[dict(match_id=1, external_id='101')],
            raw_sources=[dict(match_id=1, fixture_id='101', parameter_fixture_id='101',
                kickoff='2024-10-27T00:30:00+00:00')], session_timezone='Europe/Kiev')

    def test_identity_external_raw_and_kickoff_fixtures(self):
        row = self.row()
        self.assertEqual(f.classify(row), 'KICKOFF_TIMEZONE_OR_PARSING')
        for key, value, expected in (
            ('canonical_match_id', 2, 'FEATURE_CANONICAL_ID_MISMATCH'),
            ('external_match_id_linkage', [dict(match_id=2, external_id='101')], 'EXTERNAL_LINK_MISMATCH'),
            ('canonical_match_id', None, 'UNKNOWN'),
            ('canonical_tournament_id', 5, 'SOURCE_DATA_INCONSISTENCY'),
            ('canonical_kickoff', '2024-10-27T00:31:00+00:00', 'SOURCE_DATA_INCONSISTENCY')):
            with self.subTest(key=key, value=value):
                changed = copy.deepcopy(row)
                changed[key] = value
                self.assertEqual(f.classify(changed), expected)
        for key, value, expected in (
            ('fixture_id', '999', 'RAW_FIXTURE_ID_MISMATCH'),
            ('parameter_fixture_id', '999', 'RAW_FIXTURE_ID_MISMATCH'),
            ('match_id', 2, 'STALE_RAW_ATTACHMENT'),
            ('kickoff', '2024-10-27T01:30:00+00:00', 'SOURCE_DATA_INCONSISTENCY')):
            changed = copy.deepcopy(row)
            changed['raw_sources'][0][key] = value
            self.assertEqual(f.classify(changed), expected)
        self.assertEqual(f.delta('2024-10-27T01:30:00+00:00', row['feature_kickoff']), 3600)
        self.assertEqual(f.delta(row['canonical_kickoff'], row['feature_kickoff']), 0)
        self.assertIsNone(f.delta(None, row['feature_kickoff']))

    def test_postgres_dst_exact_equality_and_real_mismatches(self):
        for fold_hour in ('00', '01'):
            feature = development_kickoff(f'2024-10-27T{fold_hour}:30:00+00:00')
            local = feature.astimezone(ZoneInfo('Europe/Kiev'))
            self.assertNotEqual(local, feature)  # reproduces the pre-fix bug
            self.assertEqual((local-feature).total_seconds(), 0)
            identity = dict(match_id=1, kickoff=feature, tournament_id='4', external_id='101')
            for change, expected in (
                ('equal', None), ('canonical_second', 'CANONICAL_IDENTITY_MISMATCH'),
                ('tournament', 'CANONICAL_IDENTITY_MISMATCH'), ('external', 'INVALID_EXTERNAL_IDENTITY'),
                ('raw_second', p.QUARANTINE_REASON), ('duplicate', 'DUPLICATE_RAW_FIXTURE')):
                with self.subTest(hour=fold_hour, change=change):
                    class Connection:
                        def execute(inner, sql, params):
                            self.assertTrue(sql.startswith('SELECT'))
                            if 'FROM football_match ' in sql:
                                canonical = (feature+timedelta(seconds=1)).astimezone(ZoneInfo('Europe/Kiev')) if change == 'canonical_second' else local
                                return [(1, canonical, 5 if change == 'tournament' else 4)]
                            if 'football_externalmatchid' in sql:
                                self.assertIn("provider = 'api_football'", sql)
                                return [(1, '999' if change == 'external' else '101')]
                            if 'jsonb_array_elements' in sql:
                                return [(7, 1)]
                            if 'jsonb_array_length' in sql:
                                self.assertIn("data_type = 'fixture'", sql)
                                stamp = feature+timedelta(seconds=1) if change == 'raw_second' else feature
                                rows = [(7, 1, feature, stamp.isoformat(), 1)]
                                return rows*2 if change == 'duplicate' else rows
                            self.assertIn(expected, (None, p.QUARANTINE_REASON))
                            payload = {
                                'get': 'fixtures', 'errors': [], 'results': 1, 'parameters': {'id': '101'},
                                'response': [{'fixture': {'id': 101, 'date':
                                    (feature+timedelta(seconds=1) if change == 'raw_second' else feature).isoformat()}}]}
                            return [(1, payload)]
                    source = p.PostgresSource()
                    source.connection = Connection()
                    item = source.fetch([identity])[1]
                    self.assertEqual(item['reason'], expected)
                    self.assertEqual('payload' in item, expected in (None, p.QUARANTINE_REASON))

    def test_overlap_report_population_and_fail_closed(self):
        harness = population_tests.PopulationTests()
        harness.setUp()
        self.addCleanup(harness.doCleanups)
        mixed = copy.deepcopy(harness.cases['normal_ft'])
        mixed['response'][0]['goals']['home'] = 9
        mixed['response'][0]['score']['extratime'] = dict(home=1, away=0)
        harness.cases['overlap'] = mixed
        cases = [(y, c) for y in range(2020, 2025) for c in ('normal_ft', 'zero_zero')]
        cases += [(2024, c) for c in ('overlap', 'overlap', 'aet_unverified', 'pen_unverified')]
        report = harness.run_audit(cases)
        self.assertEqual(report['overall_verdict'], 'READY_FOR_MULTI_MARKET_BASELINES')
        self.assertEqual(report['unavailable_reconciliation']['unique_unavailable_rows'], 4)
        self.assertEqual(report['unavailable_reconciliation']['reason_event_count'], 6)
        self.assertEqual(report['unavailable_reconciliation']['multi_reason_rows'], 2)
        with patch.object(socket.socket, 'connect', side_effect=AssertionError('No network')), \
                patch.object(p.PostgresSource, '__enter__', side_effect=AssertionError('No DB')):
            forensic = f.build_report(harness.root/'a.csv', harness.root/'a.targets.csv', harness.root/'a.audit.json')
        self.assertTrue(forensic['evidence']['one_sidecar_row_per_feature_row'])
        self.assertEqual(forensic['unavailable_reconciliation']['unique_unavailable_rows'], 4)
        self.assertEqual(forensic['unavailable_reconciliation']['reason_event_count'], 6)
        self.assertEqual(forensic['hard_blockers_before'], {})
        self.assertFalse(forensic['warnings']['semantic_unavailable_reasons'].keys() & p.BLOCKING_REASONS)
        f.dump_new(harness.root/'forensics.json', forensic)
        self.assertEqual(json.loads((harness.root/'forensics.json').read_text()), forensic)
        with self.assertRaises(FileExistsError):
            f.dump_new(harness.root/'forensics.json', forensic)

    def test_operator_export_selects_only_metadata_and_guards_2025(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            row = self.row()
            report = dict(identity_mismatches=[row], kickoff_mismatches=[], evidence=dict(sidecar_sha256='a'*64))
            path = root/'report.json'
            path.write_text(json.dumps(report))
            queries = []
            class Connection:
                def execute(inner, sql, params=None):
                    queries.append(sql)
                    self.assertTrue(sql.startswith('SELECT'))
                    self.assertNotIn('score', sql)
                    self.assertNotIn('status', sql)
                    self.assertNotIn('SELECT match_id, data ', sql)
                    if 'current_setting' in sql:
                        return [('Europe/Kiev',)]
                    if 'FROM football_match ' in sql:
                        return [(1, development_kickoff(row['canonical_kickoff']), 4)]
                    if 'football_externalmatchid' in sql:
                        return [(2, 1, '101')]
                    return [(7, 1, development_kickoff(row['feature_kickoff']), '101', row['feature_kickoff'], '101', 1)]
            class Source:
                connection = Connection()
                def __enter__(inner):
                    return inner
                def __exit__(inner, *args):
                    pass
            with patch.object(socket.socket, 'connect', side_effect=AssertionError('No network')):
                f.export_metadata(path, root/'metadata.json', Source)
            output = json.loads((root/'metadata.json').read_text())
            self.assertEqual(len(output['rows']), 1)
            self.assertEqual(len(queries), 4)
            self.assertEqual(output['rows'][0]['raw_sources'][0]['fixture_id'], '101')
            report['identity_mismatches'][0]['feature_kickoff'] = '2025-01-01T00:00:00+00:00'
            path.write_text(json.dumps(report))
            with self.assertRaises(ValueError):
                f.export_metadata(path, root/'forbidden.json', lambda: self.fail('DB opened for 2025'))

    def test_no_training_network_or_orm_imports(self):
        tree = ast.parse(Path(f.__file__).read_text())
        imports = {n.module.split('.')[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        imports.update(a.name.split('.')[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names)
        self.assertFalse(imports & {'django', 'dotenv', 'sklearn', 'requests', 'httpx'})
        self.assertFalse(any(isinstance(n, ast.Attribute) and n.attr in ('fit', 'predict', 'predict_proba', 'commit') for n in ast.walk(tree)))


if __name__ == '__main__':
    unittest.main()
