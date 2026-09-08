"""Synthetic ML-007A2 audit, fake read-only SQL transport; no live DB or network."""
import ast
import copy
import csv
import hashlib
import json
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from predictions.services import market_target_population as p
from predictions.services.market_score_source import development_kickoff
from tests.safe import test_market_score_contract as contract_tests


class Source:
    def __init__(self, items):
        self.items = items
        self.batches = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def fetch(self, rows):
        self.batches.append(len(rows))
        return {r['match_id']: self.items[r['match_id']] for r in rows}


class PopulationTests(unittest.TestCase):
    def setUp(self):
        data = json.loads(Path('tests/safe/fixtures/ml007a1_market_scores.json').read_text())
        self.cases = {r['case']: r['payload'] for r in data['cases']}
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def fixture(self, case, year, mid):
        payload = copy.deepcopy(self.cases[case])
        date = f'{year}-06-01T15:00:00+00:00'
        payload['parameters']['id'] = str(mid)
        payload['response'][0]['fixture'].update(id=mid, date=date)
        return dict(reason=None, raw_id=mid, fetched_at=date, matched_raw=True, payload=payload)

    def run_audit(self, cases=None, suffix='a'):
        cases = cases or [(year, case) for year in range(2020, 2025) for case in ('normal_ft', 'zero_zero')]
        path = self.root / (suffix + '.csv')
        items = {}
        with path.open('w', newline='') as stream:
            writer = csv.writer(stream)
            writer.writerow(['match_id', 'start_timestamp', 'tournament_id', 'api_football_fixture_id'])
            for mid, (year, case) in enumerate(cases, 1):
                writer.writerow([mid, f'{year}-06-01T15:00:00+00:00', 1, mid])
                items[mid] = self.fixture(case, year, mid) if case else dict(reason='MISSING_RAW_FIXTURE', matched_raw=False)
        source = Source(items)
        with patch.object(socket.socket, 'connect', side_effect=AssertionError('No network')):
            report = p.build_population(path, self.root / (suffix+'.targets.csv'), self.root / (suffix+'.meta.json'),
                self.root / (suffix+'.audit.json'), lambda: source, expected_rows=len(cases), batch_size=3, git_commit='synthetic')
        self.assertLessEqual(max(source.batches), 3)
        self.assertEqual(json.loads((self.root/(suffix+'.audit.json')).read_text()), json.loads(json.dumps(report)))
        return report

    def test_counts_years_overlap_correlation_and_hashes(self):
        report = self.run_audit()
        self.assertEqual(report['overall_verdict'], 'READY_FOR_MULTI_MARKET_BASELINES')
        self.assertEqual(report['population']['feature_rows'], 10)
        self.assertTrue(report['population']['identity_equal'])
        expected = hashlib.sha256(''.join(f'{i}\n' for i in range(1, 11)).encode()).hexdigest()
        self.assertEqual(report['population']['feature_match_ids_sha256'], expected)
        for market in p.MARKETS:
            self.assertEqual(report['targets'][market]['positive'], 0 if market in ('OVER_3_5', 'AWAY_OVER_1_5') else 5)
            self.assertEqual(report['yearly']['2020'][market]['eligible'], 2)
        self.assertEqual(report['overlap']['BTTS']['OVER_2_5']['probability'], 1)
        self.assertEqual(report['binary_phi_pearson']['BTTS']['OVER_2_5'], 1)
        self.assertIsNone(report['binary_phi_pearson']['OVER_3_5']['OVER_3_5'])
        self.assertEqual(len(report['binary_phi_pearson']), 8)
        again = self.run_audit(suffix='b')
        self.assertEqual(report['metadata']['target_sidecar_sha256'], again['metadata']['target_sidecar_sha256'])
        self.assertEqual(report['target_registry'], p.target_registry())
        self.assertEqual(report['tournament_concentration']['top1_share'], 1)

    def test_negative_correlation_and_directional_overlap(self):
        for case, home, away in [('home_only', 3, 0), ('away_only', 0, 3)]:
            payload = copy.deepcopy(self.cases['zero_zero'])
            payload['response'][0]['goals'] = {'home': home, 'away': away}
            payload['response'][0]['score']['fulltime'] = {'home': home, 'away': away}
            self.cases[case] = payload
        report = self.run_audit([(y, case) for y in range(2020, 2025)
                                 for case in ('home_only', 'away_only')])
        self.assertEqual(report['binary_phi_pearson']['HOME_OVER_0_5']['AWAY_OVER_0_5'], -1)
        self.assertEqual(report['overlap']['HOME_OVER_0_5']['OVER_2_5']['probability'], 0.5)
        self.assertEqual(report['overlap']['OVER_2_5']['HOME_OVER_0_5']['probability'], 1)
        self.assertIn('ONLY_ONE_OBSERVED_CLASS', report['targets']['BTTS']['blockers'])

    def test_unavailable_rows_preserved_aet_pen_admin_ambiguity(self):
        report = self.run_audit([(2024, name) for name in ('normal_ft', 'aet_unverified', 'pen_unverified', 'awarded', 'inconsistent', None)])
        with (self.root/'a.targets.csv').open() as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(len(rows), 6)
        self.assertEqual(report['targets']['BTTS']['eligible'], 1)
        for row in rows[1:]:
            self.assertEqual(row['eligibility'], 'UNAVAILABLE')
            self.assertEqual(row['btts_yes'], '')
            self.assertTrue(row['unavailable_reason'])
        self.assertEqual(report['unavailable_reasons']['UNVERIFIED_AET_PEN_FULLTIME_CONTRACT'], 2)
        self.assertEqual(report['population']['unmatched'], 1)
        self.assertEqual(report['status_semantics']['EXTRA_TIME_FINAL']['unavailable_rows'], 1)

    def test_guard_before_payload_access_and_exact_boundaries(self):
        class Trap(dict):
            def get(self, *args):
                raise AssertionError('payload touched')
        for date in ('2019-12-31T23:59:59+00:00', '2025-01-01T00:00:00+00:00', '2024-12-31T23:30:00-01:00'):
            with self.assertRaises(ValueError):
                p.resolve_row(dict(kickoff=date), Trap())
        for date in ('2020-01-01T00:00:00+00:00', '2024-12-31T23:59:59+00:00'):
            self.assertEqual(development_kickoff(date).isoformat(), date)

    def test_csv_2025_rejected_before_source_open(self):
        path = self.root/'bad.csv'
        path.write_text('match_id,start_timestamp,tournament_id,api_football_fixture_id\n1,2025-01-01T00:00:00+00:00,1,1\n')
        with self.assertRaises(ValueError):
            p.build_population(path, self.root/'out', self.root/'meta', self.root/'audit', lambda: self.fail('DB opened'))
        self.assertFalse((self.root/'out').exists())

    def test_postgres_queries_guard_before_full_payload_and_only_select(self):
        identity = dict(match_id=1, kickoff=development_kickoff('2024-06-01T15:00:00+00:00'), tournament_id='1', external_id='1')
        for date, allowed in [('2025-01-01T00:00:00+00:00', False), (identity['kickoff'].isoformat(), True)]:
            queries = []
            class Connection:
                def execute(inner, sql, params):
                    queries.append(sql)
                    self.assertTrue(sql.startswith('SELECT'))
                    if 'FROM football_match ' in sql:
                        self.assertIn('start_timestamp < %s', sql)
                        return [(1, identity['kickoff'], 1)]
                    if 'football_externalmatchid' in sql:
                        return [(1, '1')]
                    if 'jsonb_array_length' in sql:
                        return [(1, 1, identity['kickoff'], date, 1)]
                    self.assertTrue(allowed, 'Forbidden 2025 payload fetch')
                    return [(1, self.fixture('normal_ft', 2024, 1)['payload'])]
            source = p.PostgresSource()
            source.connection = Connection()
            result = source.fetch([identity])[1]
            self.assertEqual('payload' in result, allowed)
            self.assertEqual(len(queries), 4 if allowed else 3)

    def test_readonly_transaction_rollback(self):
        from unittest.mock import MagicMock
        connection = MagicMock()
        driver = MagicMock()
        driver.connect.return_value = connection
        with patch.dict('sys.modules', psycopg=driver):
            with p.PostgresSource():
                pass
        connection.execute.assert_called_once_with('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        connection.rollback.assert_called_once()
        connection.close.assert_called_once()
        connection.commit.assert_not_called()

    def test_new_columns_outside_features_and_no_model_or_env_dependencies(self):
        # Existing contract suite executes the actual point-in-time declarations.
        contract_tests.MarketScoreContractTests('test_actual_point_in_time_feature_columns_exclude_sources').test_actual_point_in_time_feature_columns_exclude_sources()
        tree = ast.parse(Path('football/services/point_in_time.py').read_text())
        names = {'WINDOWS', 'STATS', 'ENRICHMENTS', 'CORE', 'WINDOW_FIELDS', 'FEATURE_COLUMNS'}
        nodes = [n for n in tree.body if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id in names for t in n.targets)]
        ns = {}
        exec(compile(ast.Module(body=nodes, type_ignores=[]), '<declarations>', 'exec'), ns)
        self.assertFalse(set(p.COLUMNS) & set(ns['FEATURE_COLUMNS']))
        code = Path(p.__file__).read_text()
        tree = ast.parse(code)
        imports = {n.module.split('.')[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        imports.update(a.name.split('.')[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names)
        self.assertFalse(imports & {'django', 'dotenv', 'sklearn', 'requests', 'httpx', 'numpy'})
        self.assertFalse(any(isinstance(n, ast.Attribute) and n.attr in ('fit', 'predict', 'predict_proba') for n in ast.walk(tree)))

    def test_duplicates_preserved_and_blocked(self):
        path = self.root/'duplicates.csv'
        line = '1,2024-06-01T15:00:00+00:00,1,1\n'
        path.write_text('match_id,start_timestamp,tournament_id,api_football_fixture_id\n' + line * 2)
        source = Source({1: self.fixture('normal_ft', 2024, 1)})
        report = p.build_population(path, self.root/'out', self.root/'meta', self.root/'audit',
                                    lambda: source, expected_rows=2)
        self.assertEqual(report['population']['sidecar_rows'], 2)
        self.assertEqual(report['population']['unique_match_ids'], 1)
        self.assertTrue(report['population']['identity_equal'])
        self.assertIn('DUPLICATE_FEATURE_MATCH_IDS', report['blockers'])
        self.assertEqual(report['overall_verdict'], 'BLOCKED')
        with self.assertRaises(ValueError):
            p.build_population(path, self.root/'out', self.root/'meta', self.root/'audit',
                               lambda: self.fail('existing output must be protected'))

    def test_formula_failure_is_explicit_and_hash_missing_is_counted(self):
        item = self.fixture('normal_ft', 2024, 1)
        identity = dict(match_id=1, kickoff=development_kickoff('2024-06-01T15:00:00+00:00'), external_id='1')
        with patch.object(p, 'market_targets', return_value={'available': True, 'reason': [], 'targets': {'BTTS': 2}}):
            row, reasons, _ = p.resolve_row(identity, item)
        self.assertEqual(reasons, ['TARGET_FORMULA_FAILURE'])
        self.assertEqual(row['eligibility'], 'UNAVAILABLE')
        item['payload']['non_json'] = float('nan')
        row, reasons, _ = p.resolve_row(identity, item)
        self.assertEqual(reasons, ['NON_JSON_PAYLOAD'])
        self.assertIsNone(row['source_payload_sha256'])

    def test_diagnostics_and_identity_mismatch_blocker(self):
        item = self.fixture('normal_ft', 2024, 1)
        identity = dict(match_id=1, kickoff=development_kickoff('2024-06-01T15:00:00+00:00'), external_id='1')
        item['payload']['response'][0]['score']['fulltime']['home'] = -1.5
        row, reasons, quality = p.resolve_row(identity, item)
        self.assertEqual(quality['invalid_negative_score'], 1)
        self.assertEqual(quality['non_integer_regulation_score'], 1)
        self.assertEqual(row['eligibility'], 'UNAVAILABLE')
        item['payload']['response'][0]['fixture']['id'] = 99
        row, reasons, _ = p.resolve_row(identity, item)
        self.assertIn('FIXTURE_ID_MISMATCH', set(reasons) & p.BLOCKING_REASONS)


if __name__ == '__main__':
    unittest.main()
