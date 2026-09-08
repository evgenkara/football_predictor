"""ML-005A synthetic fixtures. SimpleTestCase and inherited socket/persistence guards."""
import io
import json
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase
import numpy as np
import pandas as pd

from predictions.services import nonlinear_challenger as service
from predictions.services import coverage_signal_audit as compact
from predictions.services import global_1x2_baseline as baseline
from predictions.services import stats_value_decomposition as audit
from predictions.services.high_confidence_policy_audit import BOUNDS
from predictions.management.commands.evaluate_nonlinear_challenger_1x2 import Command
from tests.safe import test_core_vs_stats as fixtures


class NonlinearTests(SimpleTestCase):
    setUp = fixtures.CoreVsStatsTests.setUp
    write = fixtures.CoreVsStatsTests.write
    fixture = fixtures.CoreVsStatsTests.fixture

    def test_exact_recipe_nontrivial_known_values_and_model_inputs(self):
        structure = compact.coverage_structure()
        counts = pd.DataFrame([{n: s['window'] if s['side'] == 'away' else 0 for n, s in structure.items()}])
        counts['home_overall_last_5_shots_count'] = 5
        row = compact.compact_features(counts, structure).iloc[0]
        self.assertEqual(compact.COMPACT_RECIPE_VERSION, 'core_compact_coverage_v1')
        self.assertEqual(len(row), 18)
        np.testing.assert_allclose(row.iloc[:9], [1, 1, 1/32, 0, 0, 1/48, 0, 0, 1])
        np.testing.assert_allclose(row.iloc[9:], [1, 96, 1, 1, 1, 1, 1, 1, 1])
        with patch.object(compact, 'compact_features', wraps=compact.compact_features) as recipe, \
             patch.object(baseline, 'load_splits', wraps=baseline.load_splits) as loader:
            train, validation, features, available, ignored, runtime = service.prepare_inputs(self.dataset, baseline.date_intervals(**BOUNDS))
        self.assertEqual(recipe.call_count, 2)
        self.assertEqual(len(loader.call_args.args[2]), 322)
        self.assertEqual([len(features[k]) for k in ('core', 'compact')], [130, 148])
        self.assertEqual(set(train), {'match_id', 'start_timestamp', 'target_result', *features['compact']})
        self.assertEqual(ignored, 0)
        self.assertEqual(available.sum(), 11)
        for f in features['compact']:
            self.assertNotIn(f, self.measurements)
            self.assertNotIn('xg', f)
            self.assertFalse(f.startswith('target_') or f.endswith('_id'))

    def test_four_models_reference_reproduction_native_nan_and_train_only(self):
        # Existing ML-004C computes the expected references independently.
        self.rows[0][baseline.feature_sets()[0][1]] = ''
        self.write()
        reference = compact.compare(self.dataset)
        seen = []
        original_fit = service.HistGradientBoostingClassifier.fit
        pipelines = []
        original_pipeline = baseline.make_pipeline
        def make_pipeline():
            p = original_pipeline()
            pipelines.append(p)
            return p
        def hgb_fit(estimator, X, y, **kwargs):
            seen.append((X.copy(), np.array(y), dict(kwargs), estimator))
            return original_fit(estimator, X, y, **kwargs)
        with patch.object(service, 'load_reference', return_value=reference), \
             patch.object(baseline, 'make_pipeline', side_effect=make_pipeline), \
             patch.object(service.HistGradientBoostingClassifier, 'fit', hgb_fit), \
             patch.object(baseline, 'fit_probabilities', wraps=baseline.fit_probabilities) as logistic, \
             patch.object(service, 'fit_hgb', wraps=service.fit_hgb) as hgb:
            report = service.compare(self.dataset)
        self.assertEqual(logistic.call_count, 2)
        self.assertEqual(hgb.call_count, 2)
        calls = logistic.call_args_list + hgb.call_args_list
        for c in calls:
            self.assertIs(c.args[0], calls[0].args[0])
            self.assertIs(c.args[1], calls[0].args[1])
        for pipeline, c in zip(pipelines, logistic.call_args_list):
            x = c.args[0][list(c.args[2])]
            np.testing.assert_allclose(pipeline.named_steps['imputer'].statistics_, np.nanmedian(x, axis=0))
            np.testing.assert_allclose(pipeline.named_steps['scaler'].mean_, pipeline.named_steps['imputer'].transform(x).mean(axis=0))
        for x, y, kwargs, estimator in seen:
            self.assertEqual(len(x), 12)
            self.assertTrue(x.isna().any().any())  # Raw NaN reaches HGB unchanged.
            self.assertEqual(kwargs, {})  # No X_val/y_val or sample weighting.
            self.assertFalse(estimator.do_early_stopping_)
            self.assertEqual(estimator.n_iter_, 200)
            for k, v in service.HGB_PARAMETERS.items():
                self.assertEqual(estimator.get_params()[k], v)
            np.testing.assert_array_equal(y, [r['target_result'] for r in self.rows[:12]])
        self.assertEqual(set(report['models']), set(service.LABELS))
        for name, model in report['models'].items():
            self.assertLess(model['max_probability_sum_error'], 1e-12)
            self.assertEqual(model['train_identity']['count'], 12)
            self.assertEqual(model['validation_identity']['count'], 12)
        self.assertEqual(len(report['monthly_hgb_compact']), 12)
        self.assertEqual(len(report['quarterly_hgb_compact']), 4)
        self.assertEqual(report['coverage_segments_hgb_compact']['stats_history_available']['n'], 11)
        self.assertEqual(report['coverage_segments_hgb_compact']['stats_history_unavailable']['n'], 1)
        for groups in report['history_segments'].values():
            self.assertEqual(groups['all']['n'], 12)
            self.assertEqual(groups['mature_history']['n']+groups['cold_limited_history']['n'], 12)
        self.assertEqual(json.loads(json.dumps(report, allow_nan=False)), report)
        self.assertEqual(list(self.dataset.parent.iterdir()), [self.dataset])

    def test_fixed_hgb_configuration_and_actual_missing_value_predictions(self):
        expected = dict(loss='log_loss', learning_rate=.05, max_iter=200, max_leaf_nodes=31,
            min_samples_leaf=100, l2_regularization=1., early_stopping=False, random_state=0,
            categorical_features=None, class_weight=None)
        self.assertEqual(service.HGB_PARAMETERS, expected)
        x = np.arange(600, dtype=float)
        x[::4] = np.nan
        frame = pd.DataFrame(dict(x=x, target_result=np.tile(['H', 'D', 'A'], 200)))
        model, p, _, _ = service.fit_hgb(frame, frame.iloc[:10], ('x',), 'fixture')
        self.assertTrue(np.isfinite(p).all())
        np.testing.assert_allclose(p.sum(axis=1), 1)
        self.assertFalse(model.do_early_stopping_)
        mapped = baseline.ordered_probabilities(np.array([[.2, .3, .5]]), ['A', 'D', 'H'])
        np.testing.assert_array_equal(mapped, [[.5, .3, .2]])

    def test_metrics_ece_brier_thresholds_draw_and_per_class(self):
        y = np.array(['H', 'D', 'A'])
        p = np.array([[.75, .2, .05], [.2, .6, .2], [.1, .2, .7]])
        self.assertAlmostEqual(baseline.multiclass_brier(y, p), (.105+.24+.14)/3)
        self.assertAlmostEqual(baseline.calibration_diagnostics(y, p)['ece'], (.25+.4+.3)/3)
        thresholds = baseline.confidence_table(y, p)
        self.assertEqual([x['threshold'] for x in thresholds], [.4,.45,.5,.55,.6,.65,.7,.75,.8,.85,.9])
        self.assertEqual(audit.policy(y, p)['n'], 1)
        self.assertEqual(thresholds[7]['predictions_count'], 1)
        draws = service.draw_diagnostic(y, p)
        self.assertEqual(draws['predicted_D_count'], 1)
        self.assertEqual(draws['precision_D'], 1)
        self.assertEqual(draws['recall_D'], 1)
        self.assertEqual(draws['f1_D'], 1)
        self.assertEqual(draws['predicted_D_confidence_ge_060'], 1)
        self.assertEqual(draws['predicted_D_confidence_ge_075'], 0)
        self.assertEqual(draws['mean_D_probability_actual_D'], .6)
        self.assertEqual(draws['mean_D_probability_actual_non_D'], .2)
        for row in service.per_class(y, p).values():
            self.assertEqual(row['f1'], 1)
            self.assertEqual(row['support'], 1)
        no_draw = service.draw_diagnostic(y, np.tile([.6, .3, .1], (3, 1)))
        self.assertIsNone(no_draw['precision_D'])
        self.assertEqual(no_draw['f1_D'], 0)

    def test_matched_coverage_exact_n_and_kickoff_numeric_id_tie_break(self):
        frame = pd.DataFrame(dict(match_id=[10, 2, 1, 7], target_result=['A','H','D','H'],
            start_timestamp=pd.to_datetime(['2024-01-02','2024-01-02','2024-01-03','2024-01-01'], utc=True)))
        p = np.tile([.8, .1, .1], (4, 1))
        result = service.matched_coverage(frame, p, 2)
        self.assertEqual(result['n'], 2)
        self.assertEqual(result['coverage'], .5)
        self.assertEqual(result['accuracy'], 1)
        self.assertEqual(result['identity'], service.previous.identity([7, 2]))
        reordered = [2,0,3,1]
        self.assertEqual(result, service.matched_coverage(frame.iloc[reordered], p[reordered], 2))
        self.assertIsNone(service.matched_coverage(frame, p, 0)['accuracy'])
        with self.assertRaises(ValueError):
            service.matched_coverage(frame, p, 5)

    def test_churn_agreement_paired_and_history_helpers(self):
        frame, probabilities = self.fixture()
        lc, hc = probabilities['core_v1'], probabilities['core_stats_v1']
        result = service.selection_churn(frame, lc, hc)
        overlap = result['overlap']
        self.assertEqual((overlap['intersection'], overlap['union'], overlap['logistic_only'], overlap['hgb_only']), (1,4,1,2))
        self.assertEqual(overlap['jaccard'], .25)
        self.assertEqual(result['groups']['union']['identity'], service.previous.identity(frame.match_id.tolist()))
        self.assertEqual(result['hard_prediction_agreement']['same_count'], 2)
        paired = service.paired(frame.target_result.to_numpy(), lc, hc)
        self.assertEqual((paired['b'], paired['c']), (1,1))
        self.assertEqual(paired['exact_two_sided_p_value'], 1)
        np.testing.assert_array_equal(audit.stats_available(frame), [False,True,False,True])
        frame['home_prior_matches'], frame['away_prior_matches'] = [4,5,6,5], [5,5,4,6]
        np.testing.assert_array_equal(baseline.history_masks(frame)['cold_limited_history'], [True,False,True,False])

    def test_2025_stops_before_feature_loading(self):
        self.rows[-1]['start_timestamp'] = '2025-01-01T00:00:00Z'
        self.write()
        with patch.object(service, 'load_reference', return_value={}), \
             patch.object(baseline, 'load_splits') as loader, self.assertRaises(ValueError):
            service.compare(self.dataset)
        loader.assert_not_called()

    def test_logistic_regression_mismatch_stops_before_hgb(self):
        reference = compact.compare(self.dataset)
        reference['models']['core']['log_loss'] += .001
        with patch.object(service, 'load_reference', return_value=reference), \
             patch.object(service, 'fit_hgb') as hgb, self.assertRaisesMessage(ValueError, 'Regression mismatch'):
            service.compare(self.dataset)
        hgb.assert_not_called()

    def test_command_console_json_no_tuning_no_overwrite(self):
        reference = compact.compare(self.dataset)
        stdout = io.StringIO()
        with patch.object(service, 'load_reference', return_value=reference):
            call_command('evaluate_nonlinear_challenger_1x2', dataset=str(self.dataset), output=str(self.output), stdout=stdout)
        report = json.loads(self.output.read_text())
        self.assertEqual(report['final_test'], dict(locked=True, evaluated=False, features_read=False))
        for title in ('MAGICSCORE NONLINEAR 1X2 CHALLENGER', 'NONLINEAR VALUE', 'FIXED CONF >=0.75',
                      'MATCHED COVERAGE', 'DRAW DIAGNOSTIC', 'MONTHLY HGB COMPACT', 'HISTORY SEGMENTS',
                      'SELECTION CHURN', 'PAIRED CORRECTNESS', 'COMPUTE COST', str(self.output)):
            self.assertIn(title, stdout.getvalue())
        with self.assertRaises(CommandError):
            call_command('evaluate_nonlinear_challenger_1x2', dataset=str(self.dataset), output=str(self.output))
        options = {o for a in Command().create_parser('manage.py', 'evaluate_nonlinear_challenger_1x2')._actions for o in a.option_strings}
        self.assertFalse(options & {'--threshold','--max-iter','--learning-rate','--profile','--validation-to','--reference'})
