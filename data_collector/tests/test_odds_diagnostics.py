import json
import subprocess
from datetime import timedelta
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import call_command
from django.test import SimpleTestCase
from django.utils import timezone

from data_collector.services.odds_diagnostics import (
    odds_metrics, audit_odds, read_runs, known_exhausted_quota, journal_totals,
)
from data_collector.tests.test_api_football_prospective import (
    ProspectiveCollectorTestBase, FakeClient, coverage_response,
)
from predictions.models import ApiFootballOddsSnapshot


class OddsDiagnosticsTests(ProspectiveCollectorTestBase):
    def snapshot(self, hours, available=False):
        match, link = self.make_fixture(hours)
        return ApiFootballOddsSnapshot.objects.create(
            match=match, fixture_id=link.external_id, kickoff=match.start_timestamp,
            captured_at=match.start_timestamp-timedelta(hours=24), hours_to_kickoff=24,
            available=available, raw_data={'response': []})

    def test_metrics_use_canonical_inclusive_window_and_keep_rows(self):
        for hours in (6, 30, 5, 31, -1):
            self.snapshot(hours)
        self.snapshot(24, available=True)
        metrics = odds_metrics(self.now)
        self.assertEqual(metrics['total'], 6)
        self.assertEqual(metrics['live_candidate_unavailable'], 2)
        self.assertEqual(metrics['unavailable_future_outside'], 2)
        self.assertEqual(metrics['unavailable_passed'], 1)
        self.assertAlmostEqual(metrics['availability_pct'], 100/6)
        self.assertIsNone(metrics['historical_promotions'])
        self.assertEqual(metrics['capture_hours_buckets']['24-30']['available'], 1)
        before = list(ApiFootballOddsSnapshot.objects.values())
        self.assertEqual(len(audit_odds()['anomalies']), 1)  # Deliberately inconsistent raw data.
        self.assertEqual(before, list(ApiFootballOddsSnapshot.objects.values()))

    def test_audit_detects_mapping_kickoff_and_raw_disagreement(self):
        row = self.snapshot(24)
        row.match.start_timestamp += timedelta(hours=1)
        row.match.save(update_fields=['start_timestamp'])
        row.fixture_id = 'wrong'
        row.raw_data = {'response': [{'fixture': {'id': 88, 'date': self.now.isoformat()}}]}
        row.save()
        issues = audit_odds()['anomalies'][0]['issues']
        self.assertEqual(set(issues), {'canonical_mapping', 'canonical_kickoff', 'raw_counts', 'raw_identity', 'raw_kickoff'})

    def test_audit_detects_incomplete_pagination(self):
        row = self.snapshot(24)
        row.raw_data = {'response': [], 'paging': {'current': 1, 'total': 2}}
        row.save(update_fields=['raw_data'])
        self.assertEqual(audit_odds()['anomalies'][0]['issues'], ['incomplete_pagination'])

    def test_journal_captures_empty_retry_promotion_and_terminal_runs(self):
        row = self.snapshot(24)
        success = {'response': [{'fixture': {'id': int(row.fixture_id)},
                                'bookmakers': [{'id': 1, 'bets': [{'id': 1}]}]}]}
        with TemporaryDirectory() as tmp:
            log = str(Path(tmp)/'runs.jsonl')
            for response in ({'response': []}, success, None):
                from predictions.models import ApiFootballOddsCollectionState
                ApiFootballOddsCollectionState.objects.update(last_attempt_at=self.now-timedelta(hours=8), attempt_started_at=None)
                client = FakeClient([coverage_response(odds=True), response] if response else [])
                with patch('data_collector.api_football.prospective.ApiFootballClient', return_value=client):
                    call_command('collect_api_football_odds', run_log=log, stdout=StringIO())
            runs = read_runs(log)
            self.assertEqual([r['retry_promoted'] for r in runs], [0, 1, 0])
            self.assertEqual([r['empty_observations'] for r in runs], [1, 0, 0])
            self.assertEqual([r['api_requests'] for r in runs], [2, 2, 0])
            evidence = [r['candidate_evidence'][0] for r in runs]
            self.assertEqual([e['requests'] for e in evidence], [1, 1, 0])
            self.assertEqual([e['outcome'] for e in evidence], ['still_empty', 'promoted', 'terminal'])
            self.assertEqual([e['initial_state'] for e in evidence], ['unavailable', 'unavailable', 'available'])
            totals = journal_totals(runs)
            self.assertEqual(totals['retry_promoted'], 1)
            self.assertEqual(totals['successful_existing_skipped'], 1)
            self.assertEqual(totals['created'], 0)
            output = StringIO()
            call_command('report_api_football_odds', audit=True, run_log=log, stdout=output)
            self.assertEqual(json.loads(output.getvalue())['observed_runs'], totals)

    def test_seeded_reserve_and_journal_prevent_all_network(self):
        self.snapshot(24)
        with TemporaryDirectory() as tmp:
            log = str(Path(tmp)/'runs.jsonl')
            for seed in (19, None):
                client = FakeClient()
                with patch('data_collector.api_football.prospective.ApiFootballClient', return_value=client):
                    call_command('collect_api_football_odds', initial_daily_remaining=seed,
                                 max_requests=5, run_log=log, stdout=StringIO())
                self.assertEqual(client.calls, [])
            self.assertEqual(read_runs(log)[-1]['stop_reason'], 'daily_reserve')
            self.assertEqual(read_runs(log)[-1]['candidate_evidence'][0]['outcome'], 'not_attempted')
            self.assertEqual(read_runs(log)[-1]['candidate_evidence'][0]['requests'], 0)


class OddsOperationsTests(SimpleTestCase):
    def test_exhausted_quota_expires_on_utc_date_and_corruption_fails_closed(self):
        now = timezone.now()
        record = {'finished_at': now.isoformat(), 'daily_remaining': 19}
        self.assertEqual(known_exhausted_quota([record], 100, now), 19)
        self.assertIsNone(known_exhausted_quota([record], 100, now+timedelta(days=1)))
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/'runs'
            path.write_text('{broken')
            with self.assertRaises(ValueError):
                read_runs(path)

    def test_helper_only_runs_bounded_odds_and_honors_shared_lock(self):
        root = Path(__file__).resolve().parents[2]
        with TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project/'scripts').mkdir()
            (project/'.venv/bin').mkdir(parents=True)
            helper = project/'scripts/api_football_odds_retry.sh'
            helper.write_text((root/'scripts/api_football_odds_retry.sh').read_text())
            (project/'scripts/api_football_quota_policy.sh').write_text((root/'scripts/api_football_quota_policy.sh').read_text())
            python = project/'.venv/bin/python'
            python.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > args.txt\n')
            python.chmod(0o755)
            subprocess.run(['bash', str(helper)], check=True)
            args = (project/'args.txt').read_text().splitlines()
            self.assertEqual(args[:2], ['manage.py', 'collect_api_football_odds'])
            for option, value in [('--max-requests', '150'), ('--daily-reserve', '500'),
                                  ('--hours-min', '6'), ('--hours-max', '30'), ('--request-interval', '0.35')]:
                self.assertEqual(args[args.index(option)+1], value)
            import fcntl
            with (project/'logs/api_football_collection.lock').open('w') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                (project/'args.txt').unlink()
                subprocess.run(['bash', str(helper)], check=True)
                self.assertFalse((project/'args.txt').exists())
        self.assertIn('40 */2 * * * /data/projects/football_predictor/scripts/api_football_odds_retry.sh',
                      (root/'deploy/cron/football-api-odds-retry.cron').read_text())
        daily = (root/'scripts/api_football_unattended.sh').read_text()
        self.assertLess(daily.index('flock 9'), daily.index('sync_api_football_recent'))
        self.assertIn('--daily-reserve "$PROTECTED_RESERVE"', daily)
