"""Synthetic ML-007B tests: no settings, real database, raw fixtures or network."""
import json
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from predictions.services import multi_market_baselines as b


class BaselineTests(unittest.TestCase):
    def setUp(self):
        self.net = patch.object(socket.socket, 'connect', side_effect=AssertionError('No network'))
        self.net.start()
        self.addCleanup(self.net.stop)
        self.dates = ['2020-01-01T00:00:00Z', '2023-12-31T23:59:59Z',
                      '2024-01-01T00:00:00Z', '2024-12-31T23:59:59Z']
        self.features = pd.DataFrame(dict(match_id=['1', '2', '3', '4'],
            start_timestamp=self.dates, api_football_fixture_id=['11', '12', '13', '14']), dtype='string')
        self.side = pd.DataFrame(dict(match_id=['1', '2', '3', '4'], kickoff=self.dates,
            provider=['api_football']*4, provider_external_id=['11', '12', '13', '14'],
            target_registry_version=[b.REGISTRY]*4, market_target_eligible=['1', '1', '1', '0'],
            unavailable_reason=['', '', '', 'UNVERIFIED_AET_PEN_FULLTIME_CONTRACT'],
            btts_yes=['0', '1', '1', ''], over_2_5=['1', '0', '0', '']), dtype='string')

    def join(self):
        return b.strict_join(self.features, self.side, 4)

    def test_identity_exclusion_boundaries_and_no_metadata_leak(self):
        frame, pop = self.join()
        self.assertEqual(frame.match_id.tolist(), [1, 2, 3])
        self.assertEqual(pop['periods']['train'], dict(total=2, eligible=2, unavailable=0))
        self.assertEqual(pop['periods']['validation'], dict(total=2, eligible=1, unavailable=1))
        self.assertEqual(pop['unavailable'], 1)
        self.assertEqual(pop['feature_match_ids_sha256'], pop['sidecar_match_ids_sha256'])
        self.assertFalse({'unavailable_reason', 'market_target_eligible', 'target_registry_version'} & set(frame))

    def test_identity_mismatches(self):
        for column, value in [('match_id', '99'), ('kickoff', '2024-01-02T00:00:00Z'),
                              ('provider_external_id', '99'), ('provider', 'other'),
                              ('target_registry_version', 'other')]:
            with self.subTest(column=column):
                old = self.side.loc[2, column]
                self.side.loc[2, column] = value
                with self.assertRaises(ValueError):
                    self.join()
                self.side.loc[2, column] = old
        with self.assertRaises(ValueError):
            b.strict_join(self.features, self.side.iloc[::-1].reset_index(drop=True), 4)
        with self.assertRaises(ValueError):
            b.strict_join(self.features, self.side, 5)

    def test_duplicates_and_noncanonical_ids(self):
        for value in ('1', '03', '0', '-3'):
            self.features.loc[2, 'match_id'] = value
            with self.assertRaises(ValueError):
                self.join()
        self.features.loc[2, 'match_id'] = '3'
        self.side.loc[2, 'match_id'] = '1'
        with self.assertRaises(ValueError):
            self.join()

    def test_2025_and_outside_dates_rejected_on_either_side(self):
        for frame, column in [(self.features, 'start_timestamp'), (self.side, 'kickoff')]:
            for date in ('2025-01-01T00:00:00Z', '2019-12-31T23:59:59Z', '2024-01-01'):
                old = frame.loc[3, column]
                frame.loc[3, column] = date
                with self.assertRaises(ValueError):
                    self.join()
                frame.loc[3, column] = old

    def test_target_and_eligibility_encoding(self):
        for column, index, value in [('btts_yes', 0, '2'), ('over_2_5', 0, ''),
                                     ('btts_yes', 3, '0'), ('market_target_eligible', 0, 'true'),
                                     ('unavailable_reason', 0, 'bad')]:
            old = self.side.loc[index, column]
            self.side.loc[index, column] = value
            with self.assertRaises(ValueError):
                self.join()
            self.side.loc[index, column] = old

    def test_profiles_and_exact_configs(self):
        core = b.baseline.feature_sets()[0]
        structure = b.compact.coverage_structure()
        definitions = b.compact.compact_definitions(structure)
        self.assertEqual(len(core), 130)
        self.assertEqual(len((*core, *definitions)), 148)
        forbidden = set(self.side) | {'target_result', 'score', 'terminal_class'}
        self.assertFalse(forbidden & set((*core, *definitions)))
        pipeline = b.baseline.make_pipeline()
        self.assertEqual(pipeline['imputer'].strategy, 'median')
        self.assertEqual(pipeline['classifier'].get_params()['random_state'], 0)
        self.assertEqual(pipeline['classifier'].get_params()['max_iter'], 5000)
        model = b.make_hgb()
        for key, value in dict(loss='log_loss', learning_rate=.05, max_iter=200, max_leaf_nodes=31,
                               min_samples_leaf=100, l2_regularization=1., early_stopping=False,
                               random_state=0).items():
            self.assertEqual(model.get_params()[key], value)

    def diagnostic(self, y=None, p=None):
        frame = self.features.copy()
        frame.start_timestamp = pd.to_datetime(frame.start_timestamp, utc=True)
        return b.diagnostics(np.array([0, 0, 1, 1]) if y is None else y,
                             np.array([0, .25, .75, 1]) if p is None else p, frame)

    def test_metrics_brier_ece_and_calibration(self):
        d = self.diagnostic()
        self.assertEqual(d['accuracy'], 1)
        self.assertEqual(d['balanced_accuracy'], 1)
        self.assertEqual(d['roc_auc'], 1)
        self.assertEqual(d['pr_auc'], 1)
        self.assertAlmostEqual(d['brier'], .03125)
        self.assertAlmostEqual(d['ece'], .125)
        self.assertAlmostEqual(d['log_loss'], -np.log(.75)/2)
        self.assertEqual(sum(v['count'] for v in d['calibration']), 4)
        self.assertEqual(d['calibration'][0]['count'], 1)
        self.assertEqual(d['calibration'][9]['count'], 1)
        self.assertIsNone(d['calibration'][1]['absolute_calibration_gap'])
        self.assertEqual(d['directional']['negative']['precision'], 1)
        self.assertEqual(d['directional']['positive']['mean_probability'], .875)
        for p in (np.array([0, 0, 1, np.nan]), np.array([0, 0, 1, 1.1])):
            with self.assertRaises(ValueError):
                self.diagnostic(p=p)

    def test_bins_edges_thresholds_wilson_and_ranking(self):
        d = self.diagnostic(p=np.array([.1, .2, .5, .9]))
        self.assertEqual(d['calibration'][1]['count'], 1)
        self.assertEqual(d['calibration'][2]['count'], 1)
        edges = self.diagnostic(p=np.array([.3, .6, .7, 1.]))
        for index in (3, 6, 7, 9):
            self.assertEqual(edges['calibration'][index]['count'], 1)
        self.assertEqual([v['threshold'] for v in d['confidence_thresholds']], list(b.THRESHOLDS))
        self.assertEqual(d['confidence_thresholds'][1]['n'], 3)
        self.assertEqual(d['confidence_thresholds'][-1]['n'], 2)
        self.assertEqual([v['fraction'] for v in d['top_confidence']], list(b.FRACTIONS))
        self.assertTrue(all(v['n'] == 1 for v in d['top_confidence']))
        self.assertEqual(d['top_confidence'][0]['negative_prediction_share'], 1)
        self.assertAlmostEqual(b.wilson(5, 10)[0], .2365930905)
        self.assertAlmostEqual(b.wilson(5, 10)[1], .7634069095)
        self.assertEqual(b.wilson(0, 0), [None, None])

    def test_prior_and_paired(self):
        np.testing.assert_array_equal(b.prior_probability([0, 0, 0, 1], 3), [.25]*3)
        result = b.paired(np.array([0, 1, 1, 0]), np.array([.1, .1, .9, .9]), np.array([.9, .9, .9, .1]))
        self.assertEqual(result, dict(same=1, changed=3, changed_percentage=75.,
            logistic_correct_hgb_wrong=1, hgb_correct_logistic_wrong=2, both_wrong=0))

    def test_candidate_requires_probability_quality_not_accuracy(self):
        import copy
        models = {name: dict(model_id=name, **copy.deepcopy(self.diagnostic())) for name in b.MODELS}
        for name, m in models.items():
            m.update(log_loss=.7, brier=.25, roc_auc=.5, ece=.1)
        models['logistic_core']['accuracy'] = 1.
        models['hgb_compact'].update(accuracy=.6, log_loss=.6, brier=.2, roc_auc=.7, ece=.05)
        result = b.assess(models)
        self.assertEqual(result['candidate'], 'hgb_compact')
        self.assertEqual(result['label'], 'DEVELOPMENT_CHALLENGER')
        self.assertFalse(result['threshold_selected'])
        models['hgb_compact']['ece'] = .2
        self.assertEqual(b.assess(models)['label'], 'MIXED_DEVELOPMENT_EVIDENCE')

    def test_full_csv_experiment_train_only_and_deterministic_report(self):
        from predictions.services.global_dataset import COLUMNS
        from sklearn.impute import SimpleImputer
        from sklearn.preprocessing import StandardScaler
        from sklearn.linear_model import LogisticRegression
        from sklearn.ensemble import HistGradientBoostingClassifier
        from contextlib import ExitStack
        import csv
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            feature_path, side_path, audit_path = (root/n for n in ('f.csv', 's.csv', 'a.json'))
            core = b.baseline.feature_sets()[0]
            structure = b.compact.coverage_structure()
            rows, sides = [], []
            for i in range(12):
                row = dict.fromkeys(COLUMNS, '')
                row.update({c: i if i < 6 else 100+i for c in core})
                row.update({c: i % 2 for c in structure})
                row.update(match_id=str(i+1), api_football_fixture_id=str(100+i),
                           start_timestamp='2023-12-31T23:59:59Z' if i < 6 else '2024-01-01T00:00:00Z')
                rows.append(row)
                side = {c: str(self.side.iloc[0][c]) for c in self.side}
                side.update(match_id=row['match_id'], provider_external_id=row['api_football_fixture_id'],
                            kickoff=row['start_timestamp'], btts_yes=str(i % 2), over_2_5=str((i+1) % 2))
                if i == 11:
                    side.update(market_target_eligible='0', unavailable_reason='QUARANTINED', btts_yes='', over_2_5='')
                sides.append(side)
            rows[0][core[0]] = ''
            for path, records, columns in ((feature_path, rows, COLUMNS), (side_path, sides, list(self.side))):
                with path.open('w', newline='') as stream:
                    writer = csv.DictWriter(stream, fieldnames=columns)
                    writer.writeheader()
                    writer.writerows(records)
            population = dict(feature_rows=12, sidecar_rows=12,
                feature_match_ids_sha256=b.identity(pd.DataFrame(rows)),
                sidecar_match_ids_sha256=b.identity(pd.DataFrame(sides)))
            audit = dict(metadata=dict(development_source_csv_sha256=b.sha256(feature_path),
                target_sidecar_sha256=b.sha256(side_path), target_registry_version=b.REGISTRY),
                overall_verdict='READY_FOR_MULTI_MARKET_BASELINES', hard_provenance_blockers={},
                population=population, unavailable_reasons={'QUARANTINED': 1})
            audit_path.write_text(json.dumps(audit))
            prepare = b.prepare
            seen = []
            def spy(original):
                def fit(estimator, x, y=None, **kwargs):
                    self.assertEqual(len(x), 6)
                    self.assertIn(np.asarray(x).shape[1], (130, 148))
                    if isinstance(x, pd.DataFrame):
                        self.assertFalse(set(sides[0]) & set(x))
                    seen.append(type(estimator).__name__)
                    return original(estimator, x, y, **kwargs)
                return fit
            with ExitStack() as stack:
                stack.enter_context(patch.object(b, 'prepare', side_effect=lambda *args: prepare(*args, expected_rows=12)))
                for cls in (SimpleImputer, StandardScaler, LogisticRegression, HistGradientBoostingClassifier):
                    stack.enter_context(patch.object(cls, 'fit', spy(cls.fit)))
                first = b.run(feature_path, side_path, audit_path, progress=lambda _: None)
                second = b.run(feature_path, side_path, audit_path, progress=lambda _: None)
            self.assertEqual(json.dumps(first, sort_keys=True), json.dumps(second, sort_keys=True))
            self.assertEqual(seen.count('SimpleImputer'), 8)
            self.assertEqual(seen.count('StandardScaler'), 8)
            self.assertEqual(seen.count('HistGradientBoostingClassifier'), 8)
            self.assertEqual(first['results']['BTTS']['models']['prior']['n'], 5)
            audit['metadata']['target_sidecar_sha256'] = 'bad'
            audit_path.write_text(json.dumps(audit))
            with self.assertRaises(ValueError):
                prepare(feature_path, side_path, audit_path, expected_rows=12)

    def test_deterministic_json_and_offline_fit(self):
        with tempfile.TemporaryDirectory() as directory:
            a, c = Path(directory)/'a.json', Path(directory)/'b.json'
            b.baseline.write_report(self.diagnostic(), a)
            b.baseline.write_report(self.diagnostic(), c)
            self.assertEqual(a.read_bytes(), c.read_bytes())
            with self.assertRaises(FileExistsError):
                b.baseline.write_report({}, a)
        # Real deterministic fitting with Django DB access explicitly forbidden.
        x = np.array([[0.], [1.], [np.nan], [3.], [4.], [5.]])
        y = [0, 0, 1, 0, 1, 1]
        from django.db import connection
        with patch.object(
            connection,
            'ensure_connection',
            side_effect=AssertionError('DB access forbidden during offline fitting'),
        ):
            for factory in (b.baseline.make_pipeline, b.make_hgb):
                with b.threadpool_limits(limits=1):
                    a, c = factory().fit(x, y), factory().fit(x, y)
                    np.testing.assert_array_equal(
                        a.predict_proba(x),
                        c.predict_proba(x),
                    )


if __name__ == '__main__':
    unittest.main()
