import json
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import requests
from django.test import SimpleTestCase
from django.utils import timezone

from data_collector.api_football.client import ApiFootballClient
from data_collector.api_football.quota import DailyQuota, QuotaPaused
from data_collector.services.odds_diagnostics import exited_window_metrics
from data_collector.tests.test_api_football_prospective import (
    ProspectiveCollectorTestBase, FakeClient, coverage_response,
)
from predictions.models import ApiFootballOddsSnapshot


LIMITS = {'recent': 400, 'predictions': 1000, 'injuries': 1200, 'odds': 600, 'odds_retry': 1800, 'historical': 2000}


class QuotaTests(SimpleTestCase):
    def setUp(self):
        limit = patch.dict("os.environ", {"API_FOOTBALL_DAILY_LIMIT": "7500"})
        limit.start()
        self.addCleanup(limit.stop)
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'quota.json'
        self.seed(7500)

    def seed(self, remaining, used=None, day=None):
        self.path.write_text(json.dumps(dict(day=day or timezone.now().date().isoformat(),
                                            remaining=remaining, used=used or {})))

    def quota(self, consumer):
        return DailyQuota(self.path, consumer, LIMITS)

    def test_historical_cannot_touch_odds_and_odds_can_spend_reserved_allocation(self):
        self.seed(3401)
        self.quota('historical').charge(2300)
        with self.assertRaisesRegex(QuotaPaused, 'daily_reserve'):
            self.quota('historical').charge(2300)
        self.assertEqual(self.quota('odds').charge(500)[1], 3399)

    def test_caps_survive_new_clients_and_headers_never_refund(self):
        self.seed(5000, {'historical': 1999})
        day, _ = self.quota('historical').charge(2300)
        self.quota('historical').observe(day, 7500)
        with self.assertRaisesRegex(QuotaPaused, 'consumer_daily_budget'):
            self.quota('historical').charge(500)
        self.assertEqual(json.loads(self.path.read_text())['remaining'], 4999)

    def test_all_consumers_fit_7000_and_safety_floor_is_hard(self):
        self.assertEqual(sum(LIMITS.values()), 7000)
        self.seed(1001, {k: v for k, v in LIMITS.items() if k != 'odds'})
        self.quota('odds').charge(0)
        with self.assertRaisesRegex(QuotaPaused, 'daily_reserve'):
            self.quota('odds').charge(0)

    def test_no_bootstrap_probe_and_reset_only_on_next_utc_day(self):
        self.path.unlink()
        with self.assertRaises(QuotaPaused):
            self.quota('odds').charge(500)
        self.seed(0, day=(timezone.now()-timedelta(days=1)).date().isoformat())
        self.assertEqual(self.quota('odds').charge(500)[1], 7499)

    def test_corrupt_state_fails_closed(self):
        self.path.write_text('{')
        with self.assertRaises(ValueError):
            self.quota('odds').charge(500)

    def test_transport_timeout_is_charged_before_network(self):
        client = ApiFootballClient(api_key='test', cache_dir=self.directory.name, min_request_interval=0)
        self.addCleanup(client.close)
        client.quota = self.quota('odds')
        client.session.get = Mock(side_effect=requests.Timeout('mock timeout'))
        with self.assertRaises(requests.Timeout):
            client.get('odds', use_cache=False)
        self.assertEqual(json.loads(self.path.read_text())['used']['odds'], 1)
        self.assertEqual(client.request_count, 1)

    def test_optimistic_header_does_not_replace_debited_client_remaining(self):
        client = ApiFootballClient(api_key='test', cache_dir=self.directory.name, min_request_interval=0)
        self.addCleanup(client.close)
        client.quota = self.quota('odds')
        response = Mock(status_code=200, headers={'x-ratelimit-requests-remaining': '7500'})
        response.json.return_value = {'response': []}
        client.session.get = Mock(return_value=response)
        client.get('odds', use_cache=False)
        self.assertEqual(client.daily_remaining, 7499)
        self.assertEqual(json.loads(self.path.read_text())['remaining'], 7499)

    def test_http_retry_cannot_cross_shared_budget(self):
        self.seed(1001, {'odds': 599, 'odds_retry': 1800})
        client = ApiFootballClient(api_key='test', cache_dir=self.directory.name, min_request_interval=0)
        self.addCleanup(client.close)
        client.quota = self.quota('odds')
        response = Mock(status_code=429, headers={}, text='rate limit')
        client.session.get = Mock(return_value=response)
        from unittest.mock import patch
        with patch('data_collector.api_football.client.time.sleep'):
            with self.assertRaises(QuotaPaused):
                client.get('odds', use_cache=False)
        self.assertEqual(client.session.get.call_count, 1)


class PriorityTests(ProspectiveCollectorTestBase):
    def placeholder(self, match, link):
        return ApiFootballOddsSnapshot.objects.create(match=match, fixture_id=link.external_id,
            kickoff=match.start_timestamp, captured_at=self.now-timedelta(hours=1),
            hours_to_kickoff=(match.start_timestamp-self.now).total_seconds()/3600+1,
            raw_data={'response': []}, available=False)

    def test_urgent_retry_then_urgent_absent_before_later_fixtures(self):
        _, far = self.make_fixture(29)
        match, urgent = self.make_fixture(6.1)
        self.placeholder(match, urgent)
        _, absent = self.make_fixture(7)
        client = FakeClient([coverage_response(odds=True), {'response': []}, {'response': []}])
        result = self.collect('odds', client, max_requests=3)
        self.assertEqual([params['fixture'] for endpoint, params in client.calls if endpoint == 'odds'],
                         [urgent.external_id, absent.external_id])
        self.assertEqual(result['backlog']['before']['urgent_pending'], 2)
        self.assertEqual(result['backlog']['unattempted_max_requests'], 1)
        self.assertEqual(result['retry_still_empty'], 1)

    def test_same_kickoff_absent_before_empty_retry(self):
        match, retry = self.make_fixture(8)
        self.placeholder(match, retry)
        _, absent = self.make_fixture(8)
        client = FakeClient([coverage_response(odds=True), {'response': []}])
        result = self.collect('odds', client, max_requests=2)
        self.assertEqual(client.calls[-1][1]['fixture'], absent.external_id)
        self.assertEqual(result['retry_attempted'], 0)

    def test_unsupported_tail_is_classified_even_after_request_cap(self):
        self.make_fixture(7)
        unsupported, _ = self.make_fixture(29)
        from football.models import Season
        unsupported.season = Season.objects.create(tournament=self.tournament, name="Unsupported")
        unsupported.save(update_fields=['season'])
        client = FakeClient([coverage_response(odds=True), {'response': []}])
        result = self.collect('odds', client, max_requests=2)
        self.assertEqual(result['coverage_skipped'], 1)
        self.assertEqual(result['backlog']['after']['total'], 1)

    def test_schedule_disagreement_fails_closed_without_rewriting_placeholder(self):
        match, link = self.make_fixture(10)
        row = self.placeholder(match, link)
        original = ApiFootballOddsSnapshot.objects.values().get(pk=row.pk)
        match.start_timestamp += timedelta(hours=1)
        match.save(update_fields=['start_timestamp'])
        result = self.collect('odds', FakeClient([coverage_response(odds=True), {'response': []}]))
        self.assertEqual(result['provenance_quarantined'], 1)
        self.assertEqual(result['api_requests'], 0)
        self.assertEqual(ApiFootballOddsSnapshot.objects.values().get(pk=row.pk), original)

    def test_exit_metric_deduplicates_known_manifest_and_counts_absent(self):
        match, link = self.make_fixture(5)
        item = dict(match_id=match.pk, fixture_id=link.external_id,
                    kickoff=match.start_timestamp.isoformat(), coverage=None)
        runs = [dict(started_at=(self.now-timedelta(hours=1)).isoformat(), candidate_evidence=[item]),
                dict(started_at=self.now.isoformat(), candidate_evidence=[item])]
        result = exited_window_metrics(runs, self.now)
        self.assertEqual((result['exited_without_success'], result['absent']), (1, 1))


class PolicyConfigurationTests(SimpleTestCase):
    def test_deployed_shell_budgets_match_arbitration_tests(self):
        import subprocess
        root = Path(__file__).resolve().parents[2]
        result = subprocess.run(['bash', '-c',
            'API_FOOTBALL_DAILY_LIMIT=7500; PROJECT="$1"; source "$PROJECT/scripts/api_football_quota_policy.sh"; '
            'printf "%s\\n" "$API_FOOTBALL_QUOTA_BUDGETS" "$ODDS_DAILY_MAX" '
            '"$ODDS_CYCLE_MAX" "$PROTECTED_RESERVE" "$REPAIR_DAILY_MAX" "$SAFETY_RESERVE"',
            'quota-test', str(root)], check=True, capture_output=True, text=True)
        values = result.stdout.splitlines()
        from data_collector.api_football.archive_policy import BUDGETS
        self.assertEqual(json.loads(values[0]), dict(BUDGETS, match_center=650))
        self.assertEqual(values[1:], ['600', '150', '2900', '100', '1000'])

    def test_paid_shell_policy_caps_live_and_keeps_common_reserve(self):
        import subprocess
        root = Path(__file__).resolve().parents[2]
        result = subprocess.run([
            'bash', '-c',
            'API_FOOTBALL_DAILY_LIMIT=75000; PROJECT="$1"; '
            'source "$PROJECT/scripts/api_football_quota_policy.sh"; '
            'printf "%s\\n" "$API_FOOTBALL_QUOTA_BUDGETS" "$SAFETY_RESERVE"',
            'quota-test', str(root),
        ], check=True, capture_output=True, text=True)
        budgets, reserve = result.stdout.splitlines()
        self.assertEqual(json.loads(budgets)["match_center"], 6500)
        self.assertEqual(reserve, "1000")

    def test_daily_odds_cannot_use_the_retry_allocation(self):
        with TemporaryDirectory() as directory, patch.dict(
            "os.environ", {"API_FOOTBALL_DAILY_LIMIT": "7500"}
        ):
            path = Path(directory) / 'quota.json'
            path.write_text(json.dumps(dict(day=timezone.now().date().isoformat(), remaining=2300,
                                            used={'odds': 600})))
            with self.assertRaisesRegex(QuotaPaused, 'consumer_daily_budget'):
                DailyQuota(path, 'odds', LIMITS).charge(500)
            self.assertEqual(DailyQuota(path, 'odds_retry', LIMITS).charge(500)[1], 2299)
