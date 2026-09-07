"""Synthetic ML-004B audit; DB, network and model persistence forbidden."""
import hashlib
import io
import json
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase
import numpy as np
from sklearn.impute import SimpleImputer
from sklearn.preprocessing import StandardScaler
from sklearn.linear_model import LogisticRegression

from predictions.services import stats_value_decomposition as service
from predictions.services import global_1x2_baseline as baseline
from predictions.services import core_vs_stats as previous
from predictions.services.feature_registry import COLUMN_REGISTRY
from predictions.management.commands.audit_stats_value_decomposition_1x2 import Command
from tests.safe import test_core_vs_stats as fixtures


class DecompositionTests(SimpleTestCase):
    setUp = fixtures.CoreVsStatsTests.setUp
    write = fixtures.CoreVsStatsTests.write
    fixture = fixtures.CoreVsStatsTests.fixture

    def test_semantic_partition_exact_counts_and_order(self):
        sets = service.feature_sets()
        self.assertEqual([len(v) for v in sets.values()], [130, 322, 322, 514])
        self.assertEqual(sets, service.feature_sets())
        values, counts = (set(sets[k])-set(sets['core']) for k in ('values', 'coverage'))
        self.assertEqual(len(values), 192)
        self.assertEqual(len(counts), 192)
        self.assertFalse(values & counts)
        self.assertEqual(values | counts, set(self.stats))
        for group, names in (('statistics', values), ('coverage', counts)):
            for n in names:
                self.assertEqual(COLUMN_REGISTRY[n].group, group)
                self.assertEqual(COLUMN_REGISTRY[n].layer, 'statistics')
                self.assertEqual(COLUMN_REGISTRY[n].role, 'feature')
        for names in sets.values():
            self.assertEqual(names, tuple(n for n in self.features if n in names))

    def test_shared_rows_train_only_preprocessing_parameters_and_no_persistence(self):
        observed = {"imputer": [], "scaler": [], "classifier": []}

        def spy(name, original):
            def fit(estimator, X, y=None, **kwargs):
                observed[name].append((np.asarray(X, dtype=float).copy(), np.array(y), estimator))
                return original(estimator, X, y, **kwargs)
            return fit

        with patch.object(SimpleImputer, "fit", spy("imputer", SimpleImputer.fit)), \
             patch.object(StandardScaler, "fit", spy("scaler", StandardScaler.fit)), \
             patch.object(LogisticRegression, "fit", spy("classifier", LogisticRegression.fit)), \
             patch.object(baseline, 'fit_probabilities', wraps=baseline.fit_probabilities) as fit:
            report = service.compare(self.dataset)
        self.assertEqual(fit.call_count, 4)
        for call in fit.call_args_list:
            self.assertIs(call.args[0], fit.call_args_list[0].args[0])
            self.assertIs(call.args[1], fit.call_args_list[0].args[1])
        for name in observed:
            self.assertEqual([x.shape for x, _, _ in observed[name]], [(12, n) for n in (130, 322, 322, 514)])
        for i in range(4):
            x, _, imputer = observed['imputer'][i]
            np.testing.assert_array_equal(imputer.statistics_, np.nanmedian(x, axis=0))
            imputed = np.where(np.isnan(x), imputer.statistics_, x)
            sx, _, scaler = observed['scaler'][i]
            np.testing.assert_array_equal(sx, imputed)
            np.testing.assert_allclose(scaler.mean_, imputed.mean(axis=0))
            cx, cy, classifier = observed['classifier'][i]
            np.testing.assert_allclose(cx, scaler.transform(imputed))
            np.testing.assert_array_equal(cy, [r['target_result'] for r in self.rows[:12]])
            for key, value in baseline.LOGISTIC_PARAMETERS.items():
                self.assertEqual(classifier.get_params()[key], value)
        self.assertEqual(report['train']['rows'], 12)
        self.assertEqual(report['validation']['rows'], 12)
        self.assertEqual(report['threshold'], .75)
        self.assertFalse(report['final_test']['features_read'])
        self.assertEqual(json.loads(json.dumps(report, allow_nan=False)), report)
        self.assertEqual(list(self.dataset.parent.iterdir()), [self.dataset])
        for segments in report['stats_availability'].values():
            self.assertEqual(segments['stats_history_unavailable']['n'], 1)
            self.assertEqual(segments['stats_history_available']['n'], 11)

    def test_overlap_churn_crossings_transitions_and_paired_fixture(self):
        frame, p = self.fixture()
        core, full = p['core_v1'], p['core_stats_v1']
        result = service.selection_audit(frame, core, full)
        overlap = result['selection_overlap']
        self.assertEqual(overlap, dict(core_selected=2, stats_selected=3, union=4, intersection=1,
            core_only=1, stats_only=2, jaccard=.25, intersection_core_share=.5, intersection_stats_share=1/3))
        self.assertEqual(overlap['core_selected'], overlap['intersection']+overlap['core_only'])
        self.assertEqual(overlap['stats_selected'], overlap['intersection']+overlap['stats_only'])
        for name, ids, acc in (('core_only', [101], (1., 0.)), ('stats_only', [103, 104], (.5, 1.)), ('intersection', [102], (1., 1.))):
            row = result['churn_quality'][name]
            self.assertEqual(row['identity']['match_ids_sha256'], hashlib.sha256('\n'.join(map(str, ids)).encode()).hexdigest())
            self.assertEqual((row['core_accuracy'], row['stats_accuracy']), acc)
            self.assertEqual(sum(row['actual'].values()), row['n'])
        movement = result['confidence_movement']
        self.assertEqual(movement['upward_crossings'], overlap['stats_only'])
        self.assertEqual(movement['downward_crossings'], overlap['core_only'])
        agreement = result['hard_prediction_agreement']
        self.assertEqual(agreement['same_count'], 2)
        self.assertEqual(agreement['different_count'], 2)
        self.assertEqual(sum(sum(v.values()) for v in agreement['transitions'].values()), 2)
        self.assertEqual(agreement['transitions']['H']['D'], 2)
        paired = service.paired(frame.target_result.to_numpy(), core, full)
        self.assertEqual((paired['b'], paired['c'], paired['difference_c_minus_b']), (1, 1, 0))
        self.assertEqual(paired['exact_two_sided_p_value'], 1.)
        self.assertEqual(sum(paired[k] for k in ('both_correct', 'core_correct_stats_wrong', 'core_wrong_stats_correct', 'both_wrong')), 4)
        # Six improvements, no regressions: exact two-sided Binomial(6, .5).
        y = np.array(['H']*6)
        paired = service.paired(y, np.tile([.1, .8, .1], (6, 1)), np.tile([.8, .1, .1], (6, 1)))
        self.assertEqual(paired['exact_two_sided_p_value'], .03125)
        self.assertEqual(paired['difference_c_minus_b'], 6)
        for key, mask in (('same', np.array([False, True, False, True])), ('changed', np.array([True, False, True, False]))):
            np.testing.assert_allclose(list(result['probability_movement'][key]['mean_absolute_change'].values()), np.abs(full[mask]-core[mask]).mean(axis=0))

    def test_availability_matches_ml004a_draws_and_fixed_policy(self):
        frame, p = self.fixture()
        old = previous.diagnostics(frame, p)
        available = service.stats_available(frame)
        self.assertEqual(int(available.sum()), old['history_segments']['stats_history_available']['rows'])
        np.testing.assert_array_equal(available, [False, True, False, True])
        y, full = frame.target_result.to_numpy(), p['core_stats_v1']
        self.assertEqual(service.draw_diagnostic(y, full), dict(predicted_D_count=2, predicted_D_share=.5,
            precision=.5, recall=1., max_confidence=.9, count_ge_050=2, count_ge_075=1))
        selected = service.policy(y, full)
        self.assertEqual(selected['n'], 3)
        self.assertEqual(selected['predicted'], dict(H=1, D=1, A=1))
        self.assertEqual(selected['actual'], dict(H=1, D=1, A=1))
        self.assertEqual(service.policy(y[available], full[available])['coverage'], 1.)
        self.assertEqual(service.policy(y, p['core_v1'])['n'], 2)  # includes exactly .75

    def test_empty_sets_and_segments_are_json_safe(self):
        frame, p = self.fixture()
        uniform = np.tile([.34, .33, .33], (len(frame), 1))
        result = service.selection_audit(frame, uniform, uniform)
        self.assertIsNone(result['selection_overlap']['jaccard'])
        self.assertEqual(result['confidence_movement']['upward_crossings'], 0)
        self.assertIsNone(service.draw_diagnostic(frame.target_result.to_numpy(), uniform)['precision'])
        self.assertIsNone(service.policy(np.array([]), np.empty((0, 3)))['coverage'])
        json.dumps(result, allow_nan=False)

    def test_2025_rejected_before_features_invalid_counts_and_null_train(self):
        self.rows[-1]['start_timestamp'] = '2025-01-01T00:00:00Z'
        self.write()
        with patch.object(baseline, 'load_splits') as loader, self.assertRaises(ValueError):
            service.compare(self.dataset)
        loader.assert_not_called()
        self.rows[-1]['start_timestamp'] = '2024-01-01T00:00:00Z'
        for invalid in (-1, .5, ''):
            self.rows[0][self.counts[0]] = invalid
            self.write()
            with patch.object(baseline, 'fit_probabilities') as fit, self.assertRaises(ValueError):
                service.compare(self.dataset)
            fit.assert_not_called()
        self.rows[0][self.counts[0]] = 0
        for row in self.rows[:12]:
            row[self.measurements[0]] = ''
        self.write()
        with patch.object(baseline, 'fit_probabilities') as fit, self.assertRaisesMessage(ValueError, 'All-null train features'):
            service.compare(self.dataset)
        fit.assert_not_called()

    def test_command_json_no_tuning_no_overwrite(self):
        parser = Command().create_parser('manage.py', 'audit_stats_value_decomposition_1x2')
        options = {o for a in parser._actions for o in a.option_strings}
        self.assertTrue(options.isdisjoint({'--threshold', '--profile', '--C', '--solver', '--train-from', '--validation-to'}))
        stdout = io.StringIO()
        call_command('audit_stats_value_decomposition_1x2', dataset=str(self.dataset), output=str(self.output), stdout=stdout)
        report = json.loads(self.output.read_text())
        self.assertEqual(report['status'], 'PROVISIONAL_RESEARCH_RESULT')
        for label in ('MAGICSCORE STATS VALUE DECOMPOSITION', 'INCREMENTAL VALUE', 'SELECTION CHURN', 'CHURN QUALITY', 'PAIRED CORRECTNESS', 'STATS AVAILABLE / UNAVAILABLE', 'DRAW DIAGNOSTIC', 'COMPUTE COST', str(self.output)):
            self.assertIn(label, stdout.getvalue())
        with self.assertRaises(CommandError):
            call_command('audit_stats_value_decomposition_1x2', dataset=str(self.dataset), output=str(self.output))
        self.assertEqual({p.name for p in self.dataset.parent.iterdir()}, {'input.csv', 'report.json'})
