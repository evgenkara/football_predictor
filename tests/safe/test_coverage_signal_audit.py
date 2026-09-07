"""Synthetic CSV only; inherited socket blockers and SimpleTestCase deny I/O services."""
import io
import json
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase
import numpy as np
import pandas as pd

from predictions.services import coverage_signal_audit as service
from predictions.services import global_1x2_baseline as baseline
from predictions.services.feature_registry import COLUMN_REGISTRY
from predictions.management.commands.audit_coverage_signal_1x2 import Command
from tests.safe import test_core_vs_stats as fixtures


class CoverageAuditTests(SimpleTestCase):
    write = fixtures.CoreVsStatsTests.write

    def setUp(self):
        fixtures.CoreVsStatsTests.setUp(self)
        for i, row in enumerate(self.rows):
            row.update(tournament_id=1+i % 3, tournament_name=f'League {i % 3}', season_id=10,
                       home_team_id=20, away_team_id=30+i % 2)
        self.write()

    def test_structure_sources_and_deterministic_row_local_summaries(self):
        structure = service.coverage_structure()
        self.assertEqual(list(structure), self.counts)
        self.assertEqual(len(structure), 192)
        self.assertEqual(structure, service.coverage_structure())
        for n in structure:
            spec = COLUMN_REGISTRY[n]
            self.assertEqual((spec.role, spec.layer, spec.group), ('feature', 'statistics', 'coverage'))
        frame = pd.DataFrame([{n: 0 for n in structure}, {n: s['window'] for n, s in structure.items()}])
        result = service.compact_features(frame, structure)
        self.assertEqual(result.shape, (2, 18))
        self.assertTrue((result.iloc[0] == 0).all())
        self.assertEqual(result.iloc[1]['home_stats_available_measurements_count'], 96)
        self.assertEqual(result.iloc[1]['away_stats_coverage_last10_mean'], 1)
        pd.testing.assert_frame_equal(result, service.compact_features(frame, structure))
        pd.testing.assert_frame_equal(result.iloc[[1]], service.compact_features(frame.iloc[[1]], structure))
        # Unrelated target, metadata and values cannot affect transformation.
        polluted = frame.assign(target_result='A', match_id=99, home_overall_last_5_xg_avg=999)
        pd.testing.assert_frame_equal(result, service.compact_features(polluted, structure))
        frame.iloc[0, 0] = 6
        with self.assertRaises(ValueError):
            service.compact_features(frame, structure)

    def test_redundancy_known_duplicates_near_pairs_constants_and_correlations(self):
        x = np.arange(200) % 5
        y = x.copy()
        y[0] = 1
        report = service.redundancy(pd.DataFrame(dict(a=x, b=x, near=y, inverse=4-x, zero=0)))
        self.assertEqual(report['exact_duplicate_groups'], [['a', 'b']])
        self.assertEqual(report['distinct_columns'], 4)
        self.assertEqual(report['constant_columns'], ['zero'])
        self.assertEqual(report['near_identical_pairs'][0]['equal_fraction'], .995)
        inverse = next(r for r in report['pairwise'] if r['a'] == 'a' and r['b'] == 'inverse')
        self.assertAlmostEqual(inverse['pearson'], -1)
        self.assertAlmostEqual(inverse['spearman'], -1)
        self.assertEqual(report['columns']['zero']['zero_fraction'], 1)
        self.assertEqual(report['columns']['a']['median'], 2)
        self.assertIn(['a', 'b', 'near'], report['co_movement_groups'])
        json.dumps(report, allow_nan=False)

    def test_comparison_train_only_same_rows_params_segments_and_json(self):
        pipelines = []
        original = baseline.make_pipeline

        def make_pipeline():
            pipeline = original()
            pipelines.append(pipeline)
            return pipeline

        with patch.object(baseline, 'make_pipeline', side_effect=make_pipeline), \
             patch.object(baseline, 'fit_probabilities', wraps=baseline.fit_probabilities) as fit, \
             patch.object(service, 'redundancy', wraps=service.redundancy) as audit, \
             patch.object(service, 'provider_patterns', wraps=service.provider_patterns) as patterns:
            report = service.compare(self.dataset)
        self.assertEqual(len(audit.call_args.args[0]), 12)
        self.assertEqual(list(audit.call_args.args[0]), self.counts)
        self.assertNotIn('target_result', patterns.call_args.args[0])
        self.assertEqual([len(c.args[2]) for c in fit.call_args_list], [130, 148, 322])
        for pipeline, call in zip(pipelines, fit.call_args_list):
            train_x = call.args[0][list(call.args[2])]
            imputer = pipeline.named_steps['imputer']
            np.testing.assert_allclose(imputer.statistics_, np.nanmedian(train_x, axis=0))
            np.testing.assert_allclose(pipeline.named_steps['scaler'].mean_, imputer.transform(train_x).mean(axis=0))
            for key, value in baseline.LOGISTIC_PARAMETERS.items():
                self.assertEqual(pipeline.named_steps['classifier'].get_params()[key], value)
            self.assertIs(call.args[0], fit.call_args_list[0].args[0])
            self.assertIs(call.args[1], fit.call_args_list[0].args[1])
            self.assertLess(call.args[0].start_timestamp.max(), call.args[1].start_timestamp.min())
            self.assertFalse(set(call.args[2]) & {'target_result', 'tournament_id', 'match_id'})
        for name, model in report['models'].items():
            self.assertEqual(model['parameters'], baseline.LOGISTIC_PARAMETERS)
            self.assertEqual(model['methodology_version'], baseline.METHODOLOGY_VERSION)
            segments = report['history_segments'][name]
            self.assertEqual(segments['stats_history_unavailable']['n'], 1)
            self.assertEqual(segments['stats_history_available']['n'], 11)
            self.assertEqual(segments['mature_history']['n']+segments['cold_limited_history']['n'], 12)
            self.assertEqual(sum(r['n'] for r in report['monthly'][name].values()), 12)
            self.assertEqual(sum(r['n'] for r in report['quarterly'][name].values()), 12)
        self.assertEqual(report['threshold'], .75)
        self.assertEqual(json.loads(json.dumps(report, allow_nan=False)), report)

    def test_fixed_policy_monthly_and_concentration(self):
        structure = service.coverage_structure()
        frame = pd.DataFrame({n: [0, 1, 0] for n in structure})
        frame['target_result'] = ['H', 'D', 'A']
        frame['tournament_id'] = ['1', '2', '1']
        frame['home_prior_matches'] = [0, 5, 10]
        frame['away_prior_matches'] = [5, 5, 10]
        frame['start_timestamp'] = pd.to_datetime(['2024-01-31T23:00Z', '2024-02-01T00:00Z', '2024-12-31T23:00Z'])
        p = np.array([[.75, .15, .1], [.1, .8, .1], [.2, .2, .6]])
        report = service.evaluation(frame, p)
        self.assertEqual(report['monthly']['2024-01']['fixed_075']['n'], 1)
        self.assertEqual(report['monthly']['2024-02']['fixed_075']['accuracy'], 1)
        self.assertEqual(report['monthly']['2024-12']['fixed_075']['n'], 0)
        self.assertEqual(report['tournament_concentration']['tournaments_represented'], 2)
        self.assertEqual(report['tournament_concentration']['top1_share'], .5)
        self.assertEqual(report['tournament_concentration']['top5_share'], 1)
        self.assertEqual(report['history_segments']['cold_limited_history']['n'], 1)

    def test_2025_rejected_before_feature_read_and_command_no_tuning(self):
        self.rows[-1]['start_timestamp'] = '2025-01-01T00:00:00Z'
        self.write()
        with patch.object(baseline, 'load_splits') as loader, self.assertRaises(ValueError):
            service.compare(self.dataset)
        loader.assert_not_called()
        parser = Command().create_parser('manage.py', 'audit_coverage_signal_1x2')
        options = {o for a in parser._actions for o in a.option_strings}
        self.assertFalse(options & {'--threshold', '--profile', '--C', '--train-from', '--validation-to'})

    def test_command_writes_valid_json_and_rejects_overwrite(self):
        call_command('audit_coverage_signal_1x2', dataset=str(self.dataset), output=str(self.output), stdout=io.StringIO())
        self.assertEqual(json.loads(self.output.read_text())['status'], 'PROVISIONAL_RESEARCH_RESULT')
        with self.assertRaises(CommandError):
            call_command('audit_coverage_signal_1x2', dataset=str(self.dataset), output=str(self.output))

    def test_provider_patterns_use_team_side_and_no_target(self):
        structure = service.coverage_structure()
        counts = pd.DataFrame({n: [s['window'] if s['side'] == 'home' else 0, 0]
                               for n, s in structure.items()})
        meta = pd.DataFrame(dict(start_timestamp=pd.to_datetime(['2020-01-01', '2023-12-31'], utc=True),
            tournament_id=['1', '2'], tournament_name=['A', 'B'], season_id=['10', '20'],
            home_team_id=['h', 'h'], away_team_id=['a', 'a'],
            home_prior_matches=[20, 0], away_prior_matches=[20, 0]))
        result = service.provider_patterns(meta, counts, structure)
        teams = {r['group']['team_id']: r for r in result['teams']}
        self.assertEqual(teams['h']['stats_history_percent'], 50)
        self.assertEqual(teams['a']['stats_history_percent'], 0)
        self.assertEqual(result['aggregate_depth']['mean'], .25)
        self.assertEqual(len(result['month']), 2)
        years = {r['group']['year']: r for r in result['year']}
        self.assertEqual(years['2020']['stats_history_percent'], 100)
        self.assertEqual(years['2023']['stats_history_percent'], 0)
