"""Offline synthetic walk-forward contracts; run via scripts.run_ml007c --test."""
import copy
import json
from pathlib import Path
import socket
import tempfile
import unittest
from contextlib import ExitStack
from unittest.mock import patch

import numpy as np
import pandas as pd
from sklearn.impute import SimpleImputer
from sklearn.preprocessing import StandardScaler
from sklearn.linear_model import LogisticRegression
from sklearn.ensemble import HistGradientBoostingClassifier

from predictions.services import multi_market_walk_forward as w
from predictions.services import multi_market_baselines as b


class WalkForwardTests(unittest.TestCase):
    def frame(self):
        dates = ['2020-01-01T00:00:00Z', '2021-12-31T23:59:59Z',
                 '2022-01-01T00:00:00Z', '2022-12-31T23:59:59Z',
                 '2023-01-01T00:00:00Z', '2023-12-31T23:59:59Z',
                 '2024-01-01T00:00:00Z', '2024-12-31T23:59:59Z']
        return pd.DataFrame(dict(match_id=range(1, 9), start_timestamp=pd.to_datetime(dates, utc=True),
            btts_yes=[0, 1]*4, over_2_5=[1, 0]*4, x=[np.nan, 2., 20., 22., 200., 202., 2000., 2002.]))

    def test_exact_boundaries_expanding_and_no_future(self):
        frame = self.frame()
        previous = set()
        for year, count in ((2022, 2), (2023, 4), (2024, 6)):
            train, val = w.fold_masks(frame, year)
            self.assertEqual(frame.loc[train].match_id.tolist(), list(range(1, count+1)))
            self.assertEqual(frame.loc[val].match_id.tolist(), [count+1, count+2])
            self.assertTrue(previous <= set(frame.loc[train].match_id))
            self.assertFalse((train & val).any())
            previous = set(frame.loc[train].match_id)
        with self.assertRaises(ValueError):
            w.fold_masks(frame, 2025)

    def test_2025_rejected_before_labels_predict_or_metrics(self):
        frame = self.frame().drop(columns=['btts_yes', 'over_2_5'])
        frame.loc[7, 'start_timestamp'] = pd.Timestamp('2025-01-01', tz='UTC')
        with self.assertRaisesRegex(ValueError, '2025 forbidden'):
            w.fold_masks(frame, 2024)
        with patch.object(b, 'make_hgb', side_effect=AssertionError('Must not instantiate')):
            with self.assertRaisesRegex(ValueError, '2025 forbidden'):
                w.fit_predict('hgb_core', frame.iloc[:6], frame.iloc[6:], 'btts_yes', {'core': ['x']})
        clean = self.frame()
        with self.assertRaisesRegex(ValueError, 'Future rows'):
            w.fit_predict('prior', clean.iloc[:7], clean.iloc[6:], 'btts_yes', {})

    def test_all_fold_train_only_real_transformers_and_estimators(self):
        frame = self.frame()
        profiles = {'core': ['x'], 'compact': ['x']}
        for year in w.YEARS:
            tm, vm = w.fold_masks(frame, year)
            train, val = frame.loc[tm], frame.loc[vm]
            observed = {}
            def spy(cls, original):
                def fit(estimator, x, y=None, **kwargs):
                    self.assertEqual(len(x), len(train))
                    if isinstance(x, pd.DataFrame):
                        self.assertEqual(x.index.tolist(), train.index.tolist())
                        self.assertEqual(x.columns.tolist(), ['x'])
                    result = original(estimator, x, y, **kwargs)
                    observed[cls.__name__] = estimator
                    return result
                return fit
            with ExitStack() as stack:
                for cls in (SimpleImputer, StandardScaler, LogisticRegression, HistGradientBoostingClassifier):
                    stack.enter_context(patch.object(cls, 'fit', spy(cls, cls.fit)))
                for name in w.MODELS:
                    p, info = w.fit_predict(name, train, val, 'btts_yes', profiles)
                    self.assertEqual(len(p), 2)
                    if name == 'logistic_compact':
                        self.assertEqual(info['parameters'], b.baseline.LOGISTIC_PARAMETERS)
                    elif name.startswith('hgb'):
                        self.assertEqual(info['parameters'], b.make_hgb().get_params())
                        self.assertEqual(info['iterations'], 200)
            median = train.x.median()
            self.assertEqual(observed['SimpleImputer'].statistics_[0], median)
            self.assertEqual(observed['StandardScaler'].mean_[0], train.x.fillna(median).mean())
            self.assertEqual(set(observed), {'SimpleImputer', 'StandardScaler', 'LogisticRegression', 'HistGradientBoostingClassifier'})

    def diagnostic(self):
        frame = self.frame()
        return b.diagnostics(frame.btts_yes.to_numpy(), np.array([.1, .9, .3, .7, .4, .6, .5, 1]), frame)

    def test_exact_diagnostic_semantics(self):
        d = self.diagnostic()
        self.assertEqual([r['threshold'] for r in d['confidence_thresholds']], list(b.THRESHOLDS))
        self.assertEqual([r['fraction'] for r in d['top_confidence']], list(b.FRACTIONS))
        self.assertEqual(sum(r['count'] for r in d['calibration']), 8)
        for i in (1, 3, 4, 5, 6, 7):
            self.assertEqual(d['calibration'][i]['count'], 1)
        self.assertEqual(d['calibration'][9]['count'], 2)
        self.assertEqual(w.MIN_BIN_COUNT, 100)
        # Same confidence, shuffled input: numeric ID resolves same-kickoff ties.
        f = self.frame().iloc[[1, 0]].copy()
        f.start_timestamp = pd.Timestamp('2022-01-01', tz='UTC')
        tied = b.diagnostics(np.array([1, 0]), np.array([.75, .75]), f)
        self.assertEqual(tied['top_confidence'][0]['accuracy'], 0.)

    def test_paired_correctness_partition(self):
        result = w.paired(np.array([0, 0, 1, 1]), np.array([.1, .9, .1, .9]), np.array([.1, .9, .9, .1]))
        self.assertEqual(result, dict(same_predictions=2, changed_predictions=2, changed_share=.5,
            both_correct=1, both_wrong=1, logistic_correct_hgb_wrong=1, hgb_correct_logistic_wrong=1))

    def synthetic_folds(self):
        folds = {}
        for year in w.YEARS:
            a = self.diagnostic()
            z = copy.deepcopy(a)
            for key in w.METRICS:
                a[key] = .5
                z[key] = .49 if key in w.LOWER_BETTER else .51
            a['ece'], z['ece'] = .02, .01
            for r in z['top_confidence']:
                r['accuracy'] = .9
            for r in a['top_confidence']:
                r['accuracy'] = .8
            folds[str(year)] = dict(validation_n=year-2020,
                models=dict(prior=a, logistic_compact=a, hgb_core=a, hgb_compact=z),
                comparisons=dict(hgb_vs_logistic=w.comparison(a, z), compact_vs_core=w.comparison(a, z)))
        return folds

    def test_delta_direction_core_compact_summary_and_verdict(self):
        folds = self.synthetic_folds()
        s = w.summarize(folds, 'compact_vs_core')
        self.assertTrue(all(v == 3 for v in s['wins'].values()))
        self.assertAlmostEqual(s['validation_n_weighted_deltas']['log_loss'], -.01)
        self.assertEqual(s['winning_years']['ece'], list(w.YEARS))
        self.assertEqual(s['top_fraction_accuracy_wins']['0.05'], 3)
        verdict = w.assessment(folds, s, s)
        self.assertEqual(verdict['market_verdict'], 'ROBUST_DEVELOPMENT_CHALLENGER')
        self.assertEqual(verdict['feature_profile_verdict'], 'HGB_COMPACT_PREFERRED')
        self.assertEqual(verdict['value_layer_readiness'], 'READY_FOR_VALUE_LAYER_RESEARCH')
        folds['2022']['comparisons']['compact_vs_core']['delta_b_minus_a']['log_loss'] = .01
        mixed = w.summarize(folds, 'compact_vs_core')
        self.assertEqual(mixed['losing_years']['log_loss'], [2022])
        self.assertAlmostEqual(mixed['validation_n_weighted_deltas']['log_loss'], -.05/9)
        self.assertEqual(w.assessment(folds, s, mixed)['feature_profile_verdict'], 'CORE_COMPACT_DIFFERENCE_INCONCLUSIVE')
        folds['2022']['models']['hgb_compact']['ece'] = .1
        self.assertEqual(w.assessment(folds, s, mixed)['market_verdict'], 'MIXED_TEMPORAL_EVIDENCE')

    def test_reverse_profile_and_not_robust_evidence(self):
        folds = self.synthetic_folds()
        for fold in folds.values():
            for metric in w.METRICS:
                fold['comparisons']['compact_vs_core']['delta_b_minus_a'][metric] *= -1
        hgl = w.summarize(folds, 'hgb_vs_logistic')
        cvc = w.summarize(folds, 'compact_vs_core')
        self.assertEqual(w.assessment(folds, hgl, cvc)['feature_profile_verdict'], 'HGB_CORE_PREFERRED')
        folds['2022']['models']['hgb_compact']['log_loss'] = 1.
        verdict = w.assessment(folds, hgl, cvc)
        self.assertEqual(verdict['market_verdict'], 'NOT_ROBUST')
        self.assertEqual(verdict['value_layer_readiness'], 'MORE_MODEL_RESEARCH_REQUIRED')
        self.assertFalse(verdict['evidence']['proper_scores_better_than_prior_every_year'])

    def test_confidence_absent_tiny_instability_and_overconfidence(self):
        folds = self.synthetic_folds()
        for i, year in enumerate(w.YEARS):
            row = folds[str(year)]['models']['hgb_compact']['confidence_thresholds'][2]
            row.update(n=0 if i == 0 else 200, accuracy=None if i == 0 else .5+i*.15,
                       mean_confidence=None if i == 0 else .9)
        table = w.confidence_robustness(folds)['hgb_compact'][0]
        self.assertEqual(table['absent_years'], [2022])
        self.assertTrue(table['years'][0]['tiny_n'])
        self.assertTrue(table['large_accuracy_instability'])
        self.assertFalse(table['systematic_overconfidence'])

    def test_input_preflight_before_target_read_and_identity_hashes(self):
        # Use the committed reference metadata, but no full dataset or score read.
        root = Path('artifacts/ml')
        reference = json.loads((root/'ml007b_multi_market_baselines.json').read_text())
        ids = self.frame()[['match_id', 'start_timestamp']].astype('string')
        ids['api_football_fixture_id'] = ids.match_id
        paths = ['features.csv', 'side.csv', root/'ml007a4_market_target_population.json', root/'ml007b_multi_market_baselines.json']
        hashes = [reference['inputs']['source_feature_csv_sha256'], reference['inputs']['target_sidecar_sha256'],
                  reference['inputs']['audit_sha256'], 'refhash']
        for which in ('feature', 'side'):
            bad = ids.copy()
            bad.loc[7, 'start_timestamp'] = '2025-01-01T00:00:00Z'
            side = (bad if which == 'side' else ids).rename(columns={'start_timestamp': 'kickoff'})
            reads = [bad] if which == 'feature' else [ids, side]
            with patch.object(b, 'sha256', side_effect=hashes), patch.object(pd, 'read_csv', side_effect=reads) as read:
                with self.assertRaisesRegex(ValueError, '2025 forbidden'):
                    w.prepare(*paths)
                self.assertEqual(read.call_count, len(reads))
                self.assertFalse(any(set(b.TARGETS[t][0] for t in b.TARGETS) & set(c.kwargs['usecols']) for c in read.call_args_list))
        with patch.object(b, 'sha256', return_value='bad'), patch.object(pd, 'read_csv') as read:
            with self.assertRaisesRegex(ValueError, 'hash/registry'):
                w.prepare(*paths)
            read.assert_not_called()

    def test_full_orchestration_deterministic_science_no_db_network_persistence(self):
        frame = self.frame()
        profiles = dict(core=['x'], compact=['x'])
        reference = dict(results={}, feature_profiles={}, compact_recipe={}, target_encoding={},
                         safety=dict(holdout_2025='UNTOUCHED', tuning=False, model_persistence=False,
                                     production_changes=False, db_requests=0, external_api_requests=0),
                         conventions={}, warnings=[])
        tm, vm = w.fold_masks(frame, 2024)
        for target, (column, _) in b.TARGETS.items():
            reference['results'][target] = dict(models={})
            for name in w.MODELS:
                p, _ = w.fit_predict(name, frame.loc[tm], frame.loc[vm], column, profiles)
                reference['results'][target]['models'][name] = b.diagnostics(frame.loc[vm, column], p, frame.loc[vm])
        def scientific(report):
            report = copy.deepcopy(report)
            report.pop('performance')
            for result in report['results'].values():
                for fold in result['folds'].values():
                    for model in fold['models'].values():
                        model.pop('fit_seconds')
                        model.pop('predict_seconds')
            return report
        from django.db import connection
        with patch.object(w, 'prepare', return_value=(frame, profiles, {}, {}, reference)), \
             patch.object(socket.socket, 'connect', side_effect=AssertionError('No network')), \
             patch.object(connection, 'ensure_connection', side_effect=AssertionError('No DB')):
            a = w.run('f', 's', 'a', 'r', progress=lambda _: None)
            z = w.run('f', 's', 'a', 'r', progress=lambda _: None)
        self.assertEqual(scientific(a), scientific(z))
        self.assertFalse(a['safety']['tuning'])
        self.assertFalse(a['safety']['model_persistence'])
        self.assertFalse(a['safety']['production_changes'])
        self.assertIn('2025 UNTOUCHED', w.console_report(a))
        with tempfile.TemporaryDirectory() as directory:
            p, q = Path(directory)/'a.json', Path(directory)/'b.json'
            b.baseline.write_report(a, p)
            b.baseline.write_report(a, q)
            self.assertEqual(p.read_bytes(), q.read_bytes())
            with self.assertRaises(FileExistsError):
                b.baseline.write_report(z, p)

    def test_real_chunk_loader_exclusion_reference_identity_and_recipe(self):
        import csv
        from predictions.services.global_dataset import COLUMNS
        source = self.frame()
        core = b.baseline.feature_sets()[0]
        structure = b.compact.coverage_structure()
        reference = json.loads(Path('artifacts/ml/ml007b_multi_market_baselines.json').read_text())
        rows, sides = [], []
        for i, record in source.iterrows():
            row = dict.fromkeys(COLUMNS, '')
            row.update({c: i+1 for c in core})
            row.update({c: i % 2 for c in structure})
            row.update(match_id=str(i+1), start_timestamp=record.start_timestamp.isoformat(),
                       api_football_fixture_id=str(i+101))
            rows.append(row)
            sides.append(dict(match_id=str(i+1), kickoff=row['start_timestamp'], provider='api_football',
                provider_external_id=str(i+101), target_registry_version=b.REGISTRY,
                market_target_eligible='1' if i < 7 else '0', unavailable_reason='' if i < 7 else 'QUARANTINED',
                btts_yes=str(i % 2) if i < 7 else '', over_2_5=str((i+1) % 2) if i < 7 else ''))
        _, pop = b.strict_join(pd.DataFrame(rows, dtype='string'), pd.DataFrame(sides, dtype='string'), 8)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fp, sp, ap, rp = (root/n for n in ('f.csv', 's.csv', 'a.json', 'r.json'))
            for path, records, columns in ((fp, rows, COLUMNS), (sp, sides, list(sides[0]))):
                with path.open('w', newline='') as stream:
                    writer = csv.DictWriter(stream, fieldnames=columns)
                    writer.writeheader()
                    writer.writerows(records)
            audit = dict(metadata=dict(development_source_csv_sha256=b.sha256(fp),
                target_sidecar_sha256=b.sha256(sp), target_registry_version=b.REGISTRY),
                overall_verdict='READY_FOR_MULTI_MARKET_BASELINES', hard_provenance_blockers={},
                population=pop, unavailable_reasons={'QUARANTINED': 1})
            ap.write_text(json.dumps(audit))
            reference['population'] = pop
            reference['inputs'].update(source_feature_csv_sha256=b.sha256(fp), target_sidecar_sha256=b.sha256(sp),
                                       audit_sha256=b.sha256(ap))
            rp.write_text(json.dumps(reference))
            frame, profiles, population, _, _ = w.prepare(fp, sp, ap, rp)
            self.assertEqual(frame.match_id.tolist(), list(range(1, 8)))
            self.assertEqual(population['yearly']['2024'], dict(total=2, eligible=1, unavailable=1))
            self.assertEqual(len(profiles['compact']), 148)
            self.assertEqual(frame[core[0]].tolist(), list(range(1, 8)))
            expected = b.compact.compact_features(pd.DataFrame(rows)[list(structure)].astype(float), structure)
            np.testing.assert_array_equal(frame[list(expected)].to_numpy(), expected.iloc[:7].to_numpy())
            self.assertFalse(set(sides[0]) & set(profiles['compact']))
            bad = copy.deepcopy(reference)
            bad['compact_recipe']['sha256'] = 'changed'
            rp.write_text(json.dumps(bad))
            with self.assertRaisesRegex(ValueError, 'recipe identity'):
                w.prepare(fp, sp, ap, rp)
            rp.write_text(json.dumps(reference))
            sides[0]['provider_external_id'] = '999'
            with sp.open('w', newline='') as stream:
                writer = csv.DictWriter(stream, fieldnames=list(sides[0]))
                writer.writeheader()
                writer.writerows(sides)
            audit['metadata']['target_sidecar_sha256'] = b.sha256(sp)
            ap.write_text(json.dumps(audit))
            reference['inputs'].update(target_sidecar_sha256=b.sha256(sp), audit_sha256=b.sha256(ap))
            rp.write_text(json.dumps(reference))
            with self.assertRaisesRegex(ValueError, 'identity mismatch'):
                w.prepare(fp, sp, ap, rp)

    def test_no_algorithms_beyond_fixed_protocol(self):
        self.assertEqual(w.MODELS, ('prior', 'logistic_compact', 'hgb_core', 'hgb_compact'))
        f = self.frame()
        with self.assertRaisesRegex(ValueError, 'No other algorithms'):
            w.fit_predict('search', f.iloc[:2], f.iloc[2:4], 'btts_yes', {})


if __name__ == '__main__':
    unittest.main()
