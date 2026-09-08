"""Synthetic expanding folds; inherited DB, socket and persistence prohibitions."""
import io
import json
from unittest.mock import patch

import numpy as np
import pandas as pd
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase

from predictions.services import hgb_walk_forward_robustness as service
from predictions.management.commands.audit_hgb_walk_forward_1x2 import Command
from tests.safe import test_core_vs_stats as fixtures


class WalkForwardTests(SimpleTestCase):
    write = fixtures.CoreVsStatsTests.write

    def setUp(self):
        fixtures.CoreVsStatsTests.setUp(self)
        template = self.rows
        self.rows = []
        for year in range(2020, 2025):
            for i in range(12):
                row = dict(template[i])
                row.update(match_id=len(self.rows)+1, tournament_id=1+i % 3,
                    start_timestamp=f'{year}-{1+3*(i//3):02d}-01T00:00:00Z')
                self.rows.append(row)
        # Three same-time rows exactly on each fold boundary; all H/D/A.
        self.write()

    def test_frozen_three_folds_actual_fits_same_ids_diagnostics_and_json(self):
        with patch.object(service.baseline, 'fit_probabilities', wraps=service.baseline.fit_probabilities) as logistic, \
             patch.object(service.frozen, 'fit_hgb', wraps=service.frozen.fit_hgb) as hgb, \
             patch.object(service.compact, 'compact_features', wraps=service.compact.compact_features) as recipe:
            report = service.compare(self.dataset)
        self.assertEqual((logistic.call_count, hgb.call_count, recipe.call_count), (3, 3, 1))
        self.assertEqual(report['status'], 'CANDIDATE_MODEL_ROBUSTNESS_AUDIT')
        self.assertEqual(report['threshold'], .75)
        self.assertEqual(report['model_recipe']['features'], list(logistic.call_args.args[2]))
        self.assertEqual(report['model_recipe']['feature_count'], 148)
        self.assertFalse(report['model_recipe']['tuning'])
        self.assertEqual(report['compact_recipe']['definitions'], service.compact.compact_definitions(service.compact.coverage_structure()))
        for k, v in service.frozen.HGB_PARAMETERS.items():
            self.assertEqual(report['model_recipe']['hgb_parameters'][k], v)
        self.assertEqual([f['year'] for f in report['folds']], [2022, 2023, 2024])
        for i, year in enumerate(service.YEARS):
            key = str(year)
            a, b = logistic.call_args_list[i], hgb.call_args_list[i]
            self.assertIs(a.args[0], b.args[0])
            self.assertIs(a.args[1], b.args[1])
            train, val = a.args[:2]
            self.assertEqual(len(train), 24+12*i)
            self.assertEqual(len(val), 12)
            boundary = pd.Timestamp(f'{year}-01-01', tz='UTC')
            self.assertTrue((train.start_timestamp < boundary).all())
            self.assertTrue((val.start_timestamp >= boundary).all())
            self.assertTrue((val.start_timestamp < pd.Timestamp(f'{year+1}-01-01', tz='UTC')).all())
            self.assertFalse(set(train.match_id) & set(val.match_id))
            self.assertEqual(set(val.start_timestamp.dt.year), {year})
            models = report['per_fold_metrics'][key]
            for name in service.LABELS:
                self.assertEqual(models[name]['train_identity'], service.previous.identity(train.match_id.tolist()))
                self.assertEqual(models[name]['validation_identity'], service.previous.identity(val.match_id.tolist()))
                self.assertEqual(set(models[name]['per_class']), {'H', 'D', 'A'})
                self.assertEqual(report['draw'][key][name]['actual_D_support'], 4)
            self.assertEqual(report['matched_coverage'][key]['hgb_top_same_n']['n'], report['fixed_075'][key]['logistic_compact']['n'])
            self.assertAlmostEqual(report['hgb_value'][key]['log_loss_improvement'], models['logistic_compact']['log_loss']-models['hgb_compact']['log_loss'])
            self.assertEqual(len(report['calibration'][key]['hgb']['bins']), 7)
            self.assertEqual(sum(r['count'] for r in report['calibration'][key]['hgb']['bins']), 12)
            self.assertEqual(sum(r['n'] for r in report['history_segments'][key].values()), 12)
            self.assertEqual(report['stats_coverage_segments'][key]['available']['n'], 11)
            self.assertEqual(report['stats_coverage_segments'][key]['unavailable']['n'], 1)
            self.assertEqual([r['n'] for r in report['quarterly'][key].values()], [3]*4)
            overlap = report['selection_churn'][key]['overlap']
            self.assertEqual(overlap['union'], overlap['intersection']+overlap['logistic_only']+overlap['hgb_only'])
            self.assertEqual(overlap['logistic_selected'], overlap['intersection']+overlap['logistic_only'])
            self.assertEqual(overlap['hgb_selected'], overlap['intersection']+overlap['hgb_only'])
            paired = report['paired_correctness'][key]
            self.assertEqual(paired['both_correct']+paired['both_wrong']+paired['b']+paired['c'], 12)
            self.assertIn('exact_two_sided_p_value', paired)
        self.assertEqual(report['final_test'], dict(locked=True, evaluated=False, features_read=False))
        self.assertEqual(json.loads(json.dumps(report, allow_nan=False)), report)
        self.assertEqual(list(self.dataset.parent.iterdir()), [self.dataset])

    def test_known_policy_wilson_calibration_draw_segments_concentration_and_pool(self):
        y = np.array(['H', 'D', 'A', 'D'])
        p = np.array([[.75,.2,.05], [.1,.8,.1], [.8,.1,.1], [.2,.6,.2]])
        row = service.policy(y, p)
        self.assertEqual((row['n'], row['correct'], row['coverage']), (3, 2, .75))
        self.assertAlmostEqual(row['accuracy'], 2/3)
        from predictions.services.high_confidence_policy_audit import wilson
        self.assertEqual(row['wilson_95'], wilson(2, 3))
        self.assertAlmostEqual(wilson(2, 3)['lower'], .2076596008020477)
        self.assertAlmostEqual(service.baseline.calibration_diagnostics(y, p)['ece'], .3125)
        draw = service.frozen.draw_diagnostic(y, p)
        self.assertEqual([draw[f'predicted_D_confidence_ge_{t}'] for t in ('050', '060', '075')], [2, 2, 1])
        frame = pd.DataFrame(dict(tournament_id=[1,2,1,3]))
        concentration = service.compact.concentration(frame, y, p)
        self.assertEqual(concentration['tournaments_represented'], 2)
        self.assertEqual(concentration['top1_share'], 2/3)
        self.assertEqual(concentration['top10_share'], 1)
        empty = service.segment(y, p, np.zeros(4, dtype=bool))
        self.assertEqual(empty['n'], 0)
        self.assertIsNone(empty['fixed_075']['accuracy'])
        policies = {'2022': {'hgb_compact': row}, '2023': {'hgb_compact': service.policy(y[:1], p[:1])}}
        metrics = {k: {'hgb_compact': dict(accuracy=.5, log_loss=1., ece=.1)} for k in policies}
        summary = service.temporal_summary(metrics, policies)['fixed_075']
        self.assertEqual(summary['total_selected'], 4)
        self.assertEqual(summary['weighted_pooled_accuracy'], .75)
        self.assertEqual(summary['minimum_yearly_accuracy'], 2/3)
        self.assertEqual(summary['maximum_yearly_accuracy'], 1)

    def test_lock_before_features_and_no_alternative_folds(self):
        self.rows[-1]['start_timestamp'] = '2025-01-01T00:00:00Z'
        self.write()
        with patch.object(service.baseline, 'load_splits') as loader, self.assertRaises(ValueError):
            service.compare(self.dataset)
        loader.assert_not_called()
        with self.assertRaises(ValueError):
            service.fold_intervals(2025)

    def test_command_json_console_no_overwrite_no_tuning_controls(self):
        stdout = io.StringIO()
        call_command('audit_hgb_walk_forward_1x2', dataset=str(self.dataset), output=str(self.output), stdout=stdout)
        self.assertEqual(json.loads(self.output.read_text())['final_test']['evaluated'], False)
        for title in ('MAGICSCORE HGB WALK-FORWARD ROBUSTNESS', 'FOLD SUMMARY', 'HGB VALUE', 'FIXED >=0.75',
                      'MATCHED COVERAGE', 'DRAW', 'QUARTERS', 'HISTORY', 'STATS COVERAGE', 'SELECTION CHURN',
                      'PAIRED CORRECTNESS', 'TEMPORAL SUMMARY', '2025: LOCKED', str(self.output)):
            self.assertIn(title, stdout.getvalue())
        with self.assertRaises(CommandError):
            call_command('audit_hgb_walk_forward_1x2', dataset=str(self.dataset), output=str(self.output))
        parser = Command().create_parser('manage.py', 'audit_hgb_walk_forward_1x2')
        custom = {o for a in parser._actions for o in a.option_strings}
        self.assertFalse(custom & {'--threshold', '--max-iter', '--learning-rate', '--profile', '--train-from', '--validation-to'})
        self.assertEqual(Command.requires_system_checks, [])
        self.assertFalse(Command.requires_migrations_checks)
