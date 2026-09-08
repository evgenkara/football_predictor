"""Synthetic SQLite only. Audit SQL is captured after fixture creation."""
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.conf import settings
from django.core.management import call_command
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from data_collector.models import ApiFootballHistoricalCursor
from football.models import Match, ExternalMatchId, RawMatchData, Team, Tournament, Season
from predictions.services import final_dataset_readiness as service


class FinalReadinessTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        assert settings.SETTINGS_MODULE == 'config.settings_test'
        assert connection.vendor == 'sqlite'
        home, away = Team.objects.create(name='Home'), Team.objects.create(name='Away')
        tournament = Tournament.objects.create(name='Synthetic league')
        season = Season.objects.create(name='Synthetic season', tournament=tournament)
        cls.matches = []
        for year in (2019, 2020, 2024, 2025):
            match = Match.objects.create(home_team=home, away_team=away, tournament=tournament,
                season=season, start_timestamp=datetime(year, 6, 1, tzinfo=timezone.utc),
                status='finished', home_score=2, away_score=1)
            cls.matches.append(match)
            ExternalMatchId.objects.create(match=match, provider='api_football', external_id=str(year))
            RawMatchData.objects.create(match=match, provider='api_football', data_type='fixture', data={})
        old = datetime.now(timezone.utc) - timedelta(days=2)
        cls.cursor = ApiFootballHistoricalCursor.objects.create(key=service.CURSOR_KEY,
            start_date=date(2010, 1, 1), end_date=date(2025, 12, 31), next_date=date(2009, 12, 31),
            phase='complete', dates_completed=(date(2025, 12, 31)-date(2010, 1, 1)).days+1,
            completed_at=old, last_run_at=old)
        ApiFootballHistoricalCursor.objects.filter(pk=cls.cursor.pk).update(updated_at=old)
        cls.manifest = service.frozen.verify_frozen_protocol()

    def setUp(self):
        for target in ('socket.socket.connect', 'socket.getaddrinfo', 'pandas.read_csv',
                       'sklearn.ensemble.HistGradientBoostingClassifier.fit',
                       'sklearn.ensemble.HistGradientBoostingClassifier.predict',
                       'sklearn.ensemble.HistGradientBoostingClassifier.predict_proba',
                       'joblib.load', 'pickle.load',
                       'predictions.services.global_dataset.GlobalDatasetBuilder.iter_rows',
                       'football.services.point_in_time.PointInTimeState.features'):
            blocker = patch(target, side_effect=AssertionError('Forbidden workflow: ' + target))
            blocker.start()
            self.addCleanup(blocker.stop)
        # Freeze verifier is tested separately unmocked; avoids source hashing mocked producers.
        self.verify = patch.object(service.frozen, 'require_final_holdout_protocol', return_value=deepcopy(self.manifest)).start()
        self.addCleanup(patch.stopall)

    def run_audit(self):
        with CaptureQueriesContext(connection) as queries:
            report = service.FinalDatasetReadinessAudit().run()
        for query in queries:
            self.assertTrue(query['sql'].split()[0].upper() in ('SELECT', 'SAVEPOINT', 'RELEASE'), query['sql'])
        self.verify.assert_called_with('magicscore_1x2_hgb_compact_v1')
        return report

    def test_complete_missing_statistics_ready_and_blind(self):
        report = self.run_audit()
        self.assertEqual(report['verdict'], 'READY_FOR_FINAL_SNAPSHOT')
        self.assertEqual(report['builder_compatibility']['total'], 148)
        self.assertEqual(report['builder_compatibility']['core'], 130)
        self.assertEqual(report['builder_compatibility']['compact'], 18)
        self.assertEqual(report['builder_compatibility']['compact_recipe_identity'], self.manifest['compact_recipe']['recipe_identity_sha256'])
        self.assertEqual(report['normalization']['coverage']['statistics']['missing'], 4)
        self.assertEqual(report['train_inventory']['annual_row_counts'], {'2020': 1, '2021': 0, '2022': 0, '2023': 0, '2024': 1})
        blind = report['final_holdout_inventory']
        self.assertEqual(blind['canonical_rows'], 1)
        self.assertTrue(blind['final_holdout_blind_inventory'])
        allowed = {'canonical_rows', 'api_football_linked', 'eligible_target_rows', 'incomplete_non_final_count',
            'missing_canonical_relations', 'missing_required_raw_fixture', 'first_kickoff', 'last_kickoff',
            'normalization', 'final_holdout_blind_inventory'}
        self.assertEqual(set(blind), allowed)
        payload = json.dumps(report, default=str, allow_nan=False)
        self.assertEqual(json.loads(payload)['final_test'], dict(locked=True, evaluated=False,
            predictions_generated=False, outcome_distribution_exposed=False))
        for forbidden in ('target_result', 'home_score', 'away_score', 'distribution":', 'probabilities', '"H"', '"D"', '"A"'):
            self.assertNotIn(forbidden, payload)

    def test_empty_statistics_not_blocker(self):
        RawMatchData.objects.create(match=self.matches[-1], provider='api_football', data_type='statistics',
                                    normalization_status='empty', data={})
        self.assertEqual(self.run_audit()['verdict'], 'READY_FOR_FINAL_SNAPSHOT')

    def test_incomplete_backfill_waiting(self):
        ApiFootballHistoricalCursor.objects.filter(pk=self.cursor.pk).update(next_date=date(2010, 1, 1),
            dates_completed=self.cursor.dates_completed-1, phase='details', completed_at=None)
        report = self.run_audit()
        self.assertEqual(report['verdict'], 'WAITING_FOR_HISTORICAL_BACKFILL')
        self.assertEqual(report['historical_backfill']['remaining_days'], 1)
        self.assertEqual(report['snapshot_mutation_risk']['level'], 'ACTIVE')

    def test_integrity_precedes_backfill(self):
        ApiFootballHistoricalCursor.objects.filter(pk=self.cursor.pk).update(next_date=date(2010, 1, 1),
            dates_completed=self.cursor.dates_completed-1, phase='discovery', completed_at=None)
        # NOT NULL constraints prevent constructing this corruption in SQLite.
        with patch.object(service.FinalDatasetReadinessAudit, 'quality', return_value={'missing_season': 1}):
            self.assertEqual(self.run_audit()['verdict'], 'BLOCKED_BY_DATA_INTEGRITY')

    def test_protocol_failure_before_any_database_read(self):
        self.verify.side_effect = service.frozen.FrozenProtocolError('drift')
        with self.assertNumQueries(0):
            report = service.FinalDatasetReadinessAudit().run()
        self.assertEqual(report['verdict'], 'BLOCKED_BY_PROTOCOL_DRIFT')
        self.assertNotIn('historical_backfill', report)

    def test_lock_and_builder_drift_stop_before_database(self):
        for change in ('locked', 'evaluated', 'schema'):
            manifest = deepcopy(self.manifest)
            if change == 'schema':
                manifest['dataset_schema'] = 'wrong'
            else:
                manifest['final_test'][change] = change == 'evaluated'
            self.verify.return_value = manifest
            with self.assertNumQueries(0):
                report = service.FinalDatasetReadinessAudit().run()
            self.assertEqual(report['verdict'], 'BLOCKED_BY_PROTOCOL_DRIFT')

    def test_errors_grouped_blind_including_older_history(self):
        for match in self.matches:
            RawMatchData.objects.create(match=match, provider='api_football', data_type='statistics',
                normalization_status='error', normalization_error='ValueError: secret-score-2:1', data={'secret': 'payload'})
        report = self.run_audit()
        self.assertEqual(report['verdict'], 'BLOCKED_BY_DATA_INTEGRITY')
        errors = report['normalization_errors']
        self.assertEqual(errors['count'], 4)
        self.assertEqual({r['research_period'] for r in errors['grouped_signatures']}, {'TRAIN', 'HOLDOUT', 'OUTSIDE'})
        self.assertNotIn('secret', json.dumps(report, default=str))
        self.assertEqual(errors['required_history_errors'], 4)

    def test_pending_and_recent_activity_not_ready(self):
        RawMatchData.objects.create(match=self.matches[0], provider='api_football', data_type='statistics',
                                    normalization_status='pending', data={})
        report = self.run_audit()
        self.assertEqual(report['verdict'], 'UNKNOWN')
        self.assertEqual(report['snapshot_mutation_risk']['level'], 'ACTIVE')

    def test_missing_inconsistent_cursor_and_unavailable_query_fail_closed(self):
        ApiFootballHistoricalCursor.objects.filter(pk=self.cursor.pk).update(dates_completed=0)
        self.assertEqual(self.run_audit()['verdict'], 'BLOCKED_BY_DATA_INTEGRITY')
        with patch.object(service.FinalDatasetReadinessAudit, 'read_cursor', return_value=None):
            self.assertEqual(self.run_audit()['verdict'], 'BLOCKED_BY_DATA_INTEGRITY')
        with patch.object(service.FinalDatasetReadinessAudit, 'section', side_effect=TimeoutError):
            self.assertEqual(self.run_audit()['verdict'], 'UNKNOWN')

    def test_command_writes_only_report_json(self):
        with TemporaryDirectory() as root, self.settings(BASE_DIR=Path(root)):
            out = io.StringIO()
            call_command('audit_final_dataset_readiness', stdout=out)
            path = Path(root)/'artifacts/ml/ml006b_final_dataset_readiness.json'
            report = json.loads(path.read_text())
            self.assertEqual(report['verdict'], 'READY_FOR_FINAL_SNAPSHOT')
            self.assertIn('2025 BLIND INVENTORY', out.getvalue())
            self.assertNotIn('affected_matches', out.getvalue())

    def test_write_guard_rejects_regressed_helper(self):
        audit = service.FinalDatasetReadinessAudit()
        audit.started = service.monotonic()
        with self.assertRaisesMessage(ValueError, 'Non-read-only'):
            audit.section(lambda: Match.objects.filter(pk=self.matches[0].pk).update(status='scheduled'))
        self.assertEqual(Match.objects.get(pk=self.matches[0].pk).status, 'finished')

    def test_recent_complete_cursor_is_active_and_unknown(self):
        ApiFootballHistoricalCursor.objects.filter(pk=self.cursor.pk).update(updated_at=datetime.now(timezone.utc))
        report = self.run_audit()
        self.assertEqual(report['snapshot_mutation_risk']['level'], 'ACTIVE')
        self.assertEqual(report['verdict'], 'UNKNOWN')

    def test_changed_cursor_and_safe_alias_warning(self):
        ExternalMatchId.objects.create(match=self.matches[0], provider='api_football', external_id='alias')
        report = self.run_audit()
        self.assertEqual(report['verdict'], 'READY_FOR_FINAL_SNAPSHOT')
        self.assertTrue(any('multiple_provider_ids_per_match' in w for w in report['warnings']))
        audit = service.FinalDatasetReadinessAudit()
        before = audit.read_cursor()
        after = dict(before, updated_at=datetime.now(timezone.utc))
        with patch.object(audit, 'read_cursor', side_effect=[before, after]):
            report = audit.run()
        self.assertTrue(report['snapshot_mutation_risk']['cursor_changed_during_audit'])
        self.assertEqual(report['verdict'], 'UNKNOWN')
