"""Pure unittest: synthetic arithmetic + source/header audit, no Django/DB/network."""
import ast
import copy
import csv
import io
import json
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from predictions.services import multi_market_target_readiness as audit


def declaration(path, name):
    tree = ast.parse((audit.ROOT / path).read_text())
    return next(node for node in tree.body if isinstance(node, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == name for t in node.targets))


class MultiMarketReadinessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Execute only the existing pure ML-002 function, without importing its ORM.
        path = 'predictions/services/global_dataset.py'
        tree = ast.parse((audit.ROOT / path).read_text())
        function = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'targets')
        namespace = {}
        exec(compile(ast.Module(body=[declaration(path, 'TARGET_COLUMNS'), function], type_ignores=[]),
                     '<existing ML-002 targets>', 'exec'), namespace)
        cls.legacy_targets = staticmethod(namespace['targets'])
        cls.report = audit.build_report()

    def test_authoritative_status_and_score_semantics(self):
        path = 'data_collector/api_football/global_collector.py'
        statuses = ast.literal_eval(declaration(path, 'STATUS_MAP').value)
        self.assertEqual([statuses[s] for s in ('FT', 'AET', 'PEN')], ['finished'] * 3)
        self.assertEqual([statuses[s] for s in ('AWD', 'WO')], ['awarded', 'walkover'])
        tree = ast.parse((audit.ROOT / path).read_text())
        refresh = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == '_refresh_match')
        assignments = {ast.unparse(n.targets[0]): ast.unparse(n.value)
                       for n in refresh.body if isinstance(n, ast.Assign)}
        self.assertEqual(assignments['goals'], "row.get('goals') or {}")
        self.assertEqual(assignments['match.home_score'], "goals.get('home')")
        self.assertEqual(assignments['match.away_score'], "goals.get('away')")
        self.assertNotIn('fulltime', ast.unparse(refresh))
        self.assertFalse(self.report['score_semantics']['safe_for_regulation_markets'])

    def test_btts_legacy_fixture_is_not_betting_certification(self):
        for h, a, expected in ((0, 0, 0), (2, 0, 0), (0, 2, 0), (1, 1, 1)):
            self.assertEqual(self.legacy_targets(h, a)['target_btts'], expected)

    def test_total_half_goal_exact_boundaries(self):
        for threshold in (1, 2, 3):
            with self.subTest(threshold=threshold):
                key = f'target_over_{threshold}_5'
                self.assertEqual(self.legacy_targets(threshold, 0)[key], 0)
                self.assertEqual(self.legacy_targets(threshold + 1, 0)[key], 1)

    def test_home_and_away_team_total_boundaries(self):
        for side in ('home', 'away'):
            for threshold in (0, 1):
                for score in (threshold, threshold + 1):
                    h, a = (score, 0) if side == 'home' else (0, score)
                    self.assertEqual(self.legacy_targets(h, a)[f'target_{side}_over_{threshold}_5'],
                                     int(score > threshold))

    def test_classes_deterministic(self):
        for h in range(5):
            for a in range(5):
                labels = self.legacy_targets(h, a)
                self.assertEqual(labels, self.legacy_targets(h, a))
                for name in audit.CANDIDATES:
                    self.assertIn(labels['target_' + name.lower()], (0, 1))

    def test_no_registry_or_push_markets_even_with_valid_arithmetic(self):
        registry = self.report['target_registry']
        self.assertIsNone(registry['identity'])
        self.assertEqual(registry['proposed_identity'], 'global_api_football_market_targets_v1')
        self.assertEqual(registry['targets'], [])
        self.assertFalse(registry['push_markets_registered'])
        self.assertEqual(registry, audit.build_report()['target_registry'])
        self.assertEqual(len(audit.CANDIDATES), 8)

    def test_finished_and_invalid_scores_rejected_by_existing_eligibility(self):
        tree = ast.parse((audit.ROOT / 'predictions/services/global_dataset.py').read_text())
        query = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == '_queryset')
        filters = {k.arg: ast.literal_eval(k.value) for n in ast.walk(query)
                   if isinstance(n, ast.Call) for k in n.keywords
                   if k.arg in ('status', 'home_score__isnull', 'away_score__isnull',
                                'home_score__gte', 'away_score__gte')}
        self.assertEqual(filters, dict(status='finished', home_score__isnull=False,
                                      away_score__isnull=False, home_score__gte=0, away_score__gte=0))
        # Evaluate the actual scalar eligibility constants on synthetic candidates.
        for status, h, a in [('awarded', 3, 0), ('live', 1, 1), ('finished', -1, 1),
                             ('finished', 1, -1), ('finished', None, 0), ('finished', 0, None)]:
            accepted = status == filters['status'] and h is not None and a is not None
            if accepted:
                accepted = h >= filters['home_score__gte'] and a >= filters['away_score__gte']
            self.assertFalse(accepted)
        self.assertTrue(self.report['eligibility']['reused_without_changes'])

    def test_2025_and_naive_dates_rejected(self):
        for value in ('2025-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00',
                      '2019-12-31T23:59:59+00:00', '2024-06-01T00:00:00',
                      '2024-12-31T23:30:00-01:00'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                audit.guard_development_timestamp(value)
        audit.guard_development_timestamp('2020-01-01T00:00:00+00:00')
        audit.guard_development_timestamp('2024-12-31T23:59:59+00:00')

    def test_metadata_guard_before_csv_open(self):
        metadata = json.loads((audit.ROOT / audit.DATASET.with_suffix('.report.json')).read_text())
        metadata['last_kickoff'] = '2025-01-01T00:00:00+00:00'
        with tempfile.TemporaryDirectory() as folder:
            dataset = Path(folder) / 'absent.csv'
            dataset.with_suffix('.report.json').write_text(json.dumps(metadata))
            with self.assertRaises(ValueError):
                audit.inspect_metadata(dataset)  # CSV does not exist: guard must run first.

    def test_csv_body_never_read_even_if_metadata_is_wrong(self):
        metadata = json.loads((audit.ROOT / audit.DATASET.with_suffix('.report.json')).read_text())
        header = [*metadata['metadata_columns'], *metadata['feature_columns'], *metadata['target_columns']]
        text = io.StringIO()
        csv.writer(text).writerow(header)

        class HeaderOnly(io.StringIO):
            def __next__(self):
                if self.tell():
                    raise AssertionError('Attempted outcome row access')
                return super().__next__()

        with patch.object(Path, 'read_text', return_value=json.dumps(metadata)), \
                patch.object(Path, 'open', return_value=HeaderOnly(text.getvalue())):
            audit.inspect_metadata(Path('synthetic.csv'))

    def test_target_feature_leakage_rejected(self):
        metadata = json.loads((audit.ROOT / audit.DATASET.with_suffix('.report.json')).read_text())
        metadata = copy.deepcopy(metadata)
        metadata['feature_columns'][0] = 'target_secret_outcome'
        header = [*metadata['metadata_columns'], *metadata['feature_columns'], *metadata['target_columns']]
        with tempfile.TemporaryDirectory() as folder:
            dataset = Path(folder) / 'synthetic.csv'
            dataset.with_suffix('.report.json').write_text(json.dumps(metadata))
            with dataset.open('w') as stream:
                csv.writer(stream).writerow(header)
            with self.assertRaisesRegex(ValueError, 'leakage'):
                audit.inspect_metadata(dataset)

    def test_no_network_no_db_no_model_and_valid_json(self):
        # Production audit imports only stdlib; importing ORM/provider/ML stacks fails this check.
        tree = ast.parse(Path(audit.__file__).read_text())
        imports = {n.module.split('.')[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        imports.update(alias.name.split('.')[0] for n in ast.walk(tree)
                       if isinstance(n, ast.Import) for alias in n.names)
        self.assertEqual(imports, {'csv', 'hashlib', 'json', 'datetime', 'pathlib'})
        with patch.object(socket.socket, 'connect', side_effect=AssertionError('Network forbidden')), \
                patch.object(Path, 'write_text', side_effect=AssertionError('Audit must be read-only')):
            report = audit.build_report()
        self.assertEqual(json.loads(json.dumps(report, allow_nan=False)), report)
        self.assertEqual(report, self.report)
        self.assertTrue(report['v1_final_holdout']['untouched'])
        for target in report['targets'].values():
            self.assertFalse(target['ready'])
            self.assertIsNone(target['positive_rate'])
            self.assertIsNone(target['eligible_rows'])


if __name__ == '__main__':
    unittest.main()
