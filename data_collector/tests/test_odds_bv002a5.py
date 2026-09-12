from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from data_collector.tests.test_api_football_prospective import ProspectiveCollectorTestBase, FakeClient, coverage_response
from data_collector.api_football.odds_scheduling import cooldown_hours, retry_due
from data_collector.services.odds_diagnostics import exited_window_metrics
from predictions.models import ApiFootballOddsSnapshot, ApiFootballOddsCollectionState


class FairnessTests(ProspectiveCollectorTestBase):
    def placeholder(self, match, link):
        return ApiFootballOddsSnapshot.objects.create(match=match, fixture_id=link.external_id,
            kickoff=match.start_timestamp, captured_at=self.now-timedelta(hours=1),
            hours_to_kickoff=(match.start_timestamp-self.now).total_seconds()/3600+1,
            raw_data={'response': []}, available=False)

    def empty_client(self, count=50):
        return FakeClient([coverage_response(odds=True)] + [{'response': []}] * count)

    def state(self, match, link, **kwargs):
        return ApiFootballOddsCollectionState.objects.create(match=match, fixture_id=link.external_id,
            selected_kickoff=match.start_timestamp, first_seen_at=self.now, **kwargs)

    def test_retry_queue_cannot_starve_first_observations(self):
        for _ in range(20):
            self.placeholder(*self.make_fixture(6.5))
        for _ in range(20):
            self.make_fixture(7)
        result = self.collect('odds', self.empty_client(), max_requests=9)
        self.assertEqual((result['first_observation_attempted'], result['retry_attempted']), (6, 2))
        self.assertEqual((result['first_observation_budget'], result['retry_budget']), (6, 2))
        self.assertEqual(result['api_requests'], 9)
        self.assertEqual(result['stop_reason'], 'max_requests')

    def test_retries_borrow_unused_first_capacity(self):
        for _ in range(10):
            self.placeholder(*self.make_fixture(7))
        result = self.collect('odds', self.empty_client(), max_requests=9)
        self.assertEqual(result['retry_attempted'], 8)
        self.assertEqual(result['borrowed_first_to_retry'], 6)

    def test_first_borrows_unused_retry_capacity(self):
        for _ in range(10):
            self.make_fixture(7)
        result = self.collect('odds', self.empty_client(), max_requests=9)
        self.assertEqual(result['first_observation_attempted'], 8)
        self.assertEqual(result['borrowed_retry_to_first'], 2)

    def test_earliest_and_tie_order_and_urgent_retry(self):
        _, far = self.make_fixture(29)
        self.placeholder(*self.make_fixture(28))
        match, retry = self.make_fixture(6.5)
        self.placeholder(match, retry)
        _, first = self.make_fixture(7)
        client = self.empty_client()
        self.collect('odds', client, max_requests=4)
        self.assertEqual([p['fixture'] for e, p in client.calls if e == 'odds'],
                         [retry.external_id, first.external_id, far.external_id])

    def test_urgent_first_beats_far_retry(self):
        self.placeholder(*self.make_fixture(29))
        _, first = self.make_fixture(6.5)
        client = self.empty_client()
        self.collect('odds', client, max_requests=2)
        self.assertEqual(client.calls[-1][1]['fixture'], first.external_id)

    def test_cooldown_and_expiry_preserve_snapshot(self):
        match, link = self.make_fixture(20)
        row = self.placeholder(match, link)
        original = ApiFootballOddsSnapshot.objects.values().get(pk=row.pk)
        state = self.state(match, link, last_attempt_at=self.now-timedelta(hours=2), consecutive_empty=3)
        result = self.collect('odds', FakeClient())
        self.assertEqual(result['retry_skipped_cooldown'], 1)
        self.assertEqual(result['api_requests'], 0)
        state.last_attempt_at = self.now-timedelta(hours=8)
        state.save()
        result = self.collect('odds', self.empty_client())
        self.assertEqual(result['retry_attempted'], 1)
        self.assertEqual(ApiFootballOddsSnapshot.objects.values().get(pk=row.pk), original)

    def test_cooldown_boundaries_and_no_attempt_limit(self):
        match, link = self.make_fixture(7)
        state = self.state(match, link, last_attempt_at=self.now-timedelta(hours=1), consecutive_empty=100)
        self.assertTrue(retry_due(state, self.now, match.start_timestamp))
        self.assertFalse(retry_due(state, self.now, self.now+timedelta(hours=5.99)))
        self.assertFalse(retry_due(state, self.now, self.now+timedelta(hours=30.01)))
        self.assertEqual([cooldown_hours(h, 0) for h in (6, 8, 12, 18, 24, 30)], [1, 2, 4, 6, 6, 6])
        self.assertEqual(cooldown_hours(18, 3), 8)

    def test_quarantine_persists_even_if_schedule_returns(self):
        match, link = self.make_fixture(10)
        row = self.placeholder(match, link)
        original = ApiFootballOddsSnapshot.objects.values().get(pk=row.pk)
        match.start_timestamp += timedelta(hours=1)
        match.save()
        result = self.collect('odds', FakeClient())
        self.assertEqual(result['provenance_quarantined'], 1)
        match.start_timestamp -= timedelta(hours=1)
        match.save()
        result = self.collect('odds', FakeClient())
        self.assertEqual(result['retry_skipped_quarantine'], 1)
        self.assertEqual(result['api_requests'], 0)
        self.assertEqual(ApiFootballOddsSnapshot.objects.values().get(pk=row.pk), original)

    def test_response_identity_conflict_quarantines_absent_without_snapshot(self):
        match, _ = self.make_fixture(12)
        client = FakeClient([coverage_response(odds=True), {'response': [{'fixture': {'id': 999}}]}])
        result = self.collect('odds', client)
        self.assertEqual(result['failed'], 1)
        self.assertEqual(result['provenance_quarantined'], 1)
        self.assertFalse(ApiFootballOddsSnapshot.objects.exists())
        self.assertTrue(ApiFootballOddsCollectionState.objects.get(match=match).quarantined_at)
        self.assertEqual(self.collect('odds', FakeClient())['api_requests'], 0)

    def test_retry_pages_cannot_spend_protected_first_budget(self):
        self.placeholder(*self.make_fixture(7))
        self.make_fixture(8)
        pages = [{'paging': {'current': n, 'total': 5}, 'response': []} for n in range(1, 6)]
        client = FakeClient([coverage_response(odds=True), pages[0], {'response': []}, pages[0], pages[1]])
        result = self.collect('odds', client, max_requests=5)
        self.assertEqual(result['first_observation_attempted'], 1)
        self.assertEqual(result['retry_attempted'], 1)
        self.assertEqual(result['candidate_evidence'][0]['outcome'], 'interrupted')
        self.assertEqual(result['api_requests'], 5)

    def test_all_unsupported_consumes_only_coverage(self):
        self.make_fixture(7)
        self.placeholder(*self.make_fixture(8))
        result = self.collect('odds', FakeClient([coverage_response(odds=False)]))
        self.assertEqual(result['api_requests'], 1)
        self.assertEqual(result['coverage_skipped'], 2)

    def test_success_is_terminal_and_snapshot_unchanged(self):
        match, link = self.make_fixture(7)
        row = self.placeholder(match, link)
        row.available = True
        row.save()
        before = ApiFootballOddsSnapshot.objects.values().get(pk=row.pk)
        self.assertEqual(self.collect('odds', FakeClient())['api_requests'], 0)
        self.assertEqual(ApiFootballOddsSnapshot.objects.values().get(pk=row.pk), before)

    def test_exit_categories_survive_absent_journal(self):
        absent, link = self.make_fixture(5)
        self.state(absent, link)
        empty, link = self.make_fixture(5)
        self.placeholder(empty, link)
        self.state(empty, link)
        conflict, link = self.make_fixture(5)
        self.state(conflict, link, quarantined_at=self.now, quarantine_reason='identity')
        error, link = self.make_fixture(5)
        self.state(error, link, first_attempted_at=self.now)
        unknown, link = self.make_fixture(5)
        self.state(unknown, link, attempt_started_at=self.now)
        result = exited_window_metrics([], self.now)
        for key in ('without_first_observation', 'with_only_empty_observation', 'after_provenance_quarantine',
                    'attempted_without_snapshot', 'attempt_status_unknown'):
            self.assertEqual(result['exited_window_'+key], 1)

    def test_per_request_window_guard_prevents_crossing_six_hours(self):
        match, _ = self.make_fixture(6.1)
        with patch('data_collector.api_football.prospective.timezone.now', return_value=self.now+timedelta(hours=.2)):
            result = self.collect('odds', self.empty_client())
        self.assertEqual(result['first_observation_attempted'], 0)
        self.assertFalse(ApiFootballOddsSnapshot.objects.exists())

    def test_initializer_is_idempotent_and_preserves_snapshots(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        match, link = self.make_fixture(20)
        row = self.placeholder(match, link)
        original = ApiFootballOddsSnapshot.objects.values().get(pk=row.pk)
        entry = dict(match_id=match.pk, fixture_id=link.external_id, kickoff=match.start_timestamp.isoformat(),
                     selected_at=self.now.isoformat(), requests=1, outcome='still_empty', coverage=True)
        with TemporaryDirectory() as directory:
            path = Path(directory)/'runs.jsonl'
            path.write_text(json.dumps(dict(started_at=self.now.isoformat(), finished_at=self.now.isoformat(),
                                            candidate_evidence=[entry]))+'\n')
            for _ in range(2):
                call_command('initialize_odds_bv002a5', run_log=str(path), stdout=StringIO())
        state = ApiFootballOddsCollectionState.objects.get(match=match)
        self.assertEqual(state.attempts, 1)
        self.assertEqual(state.consecutive_empty, 1)
        self.assertEqual(state.last_attempt_at, self.now)
        self.assertEqual(ApiFootballOddsSnapshot.objects.values().get(pk=row.pk), original)

    def test_quarantine_excludes_success_from_research_candidates(self):
        from data_collector.services.odds_diagnostics import research_odds_candidates
        match, link = self.make_fixture(7)
        row = self.placeholder(match, link)
        row.available = True
        row.save()
        self.state(match, link, quarantined_at=self.now, quarantine_reason='raw_identity')
        self.assertFalse(research_odds_candidates().exists())

    def test_unknown_interrupted_attempt_uses_newest_intent_for_cooldown(self):
        match, link = self.make_fixture(20)
        state = self.state(match, link, last_attempt_at=self.now-timedelta(hours=10),
                           attempt_started_at=self.now-timedelta(minutes=10))
        self.assertFalse(retry_due(state, self.now, match.start_timestamp))

    def test_duplicate_mapping_is_quarantined_before_http(self):
        from football.models import ExternalMatchId
        match, link = self.make_fixture(7)
        ExternalMatchId.objects.create(match=match, provider='api_football', external_id='duplicate')
        result = self.collect('odds', FakeClient())
        self.assertEqual(result['api_requests'], 0)
        self.assertTrue(ApiFootballOddsCollectionState.objects.get(match=match).quarantined_at)

    def test_unsupported_exit_is_separate_from_never_attempted(self):
        match, link = self.make_fixture(5)
        self.state(match, link, coverage_supported=False)
        result = exited_window_metrics([], self.now)
        self.assertEqual(result['exited_window_unsupported_without_attempt'], 1)
        self.assertEqual(result['exited_window_without_first_observation'], 0)

    def test_pacing_rechecks_window_before_provider_transport(self):
        from tempfile import TemporaryDirectory
        from unittest.mock import Mock
        from data_collector.api_football.client import ApiFootballClient
        from data_collector.api_football.prospective import ProspectiveContextCollector, FixtureNoLongerProspective
        with TemporaryDirectory() as directory:
            client = ApiFootballClient(api_key='test', cache_dir=directory, min_request_interval=0)
            self.addCleanup(client.close)
            client.session.get = Mock()
            collector = ProspectiveContextCollector(kind='odds', client=client, now=self.now)
            collector._active_kickoff = self.now+timedelta(hours=6.1)
            with patch('data_collector.api_football.prospective.timezone.now',
                       side_effect=[self.now, self.now+timedelta(hours=.2)]):
                with self.assertRaises(FixtureNoLongerProspective):
                    collector._request('odds', {'fixture': 'test'})
            self.assertEqual(client.request_count, 0)
            client.session.get.assert_not_called()

    def test_quarantine_rechecked_at_save_after_fetch(self):
        from data_collector.api_football.prospective import save_odds_observation, OddsProvenanceConflict
        match, link = self.make_fixture(7)
        row = self.placeholder(match, link)
        original = ApiFootballOddsSnapshot.objects.values().get(pk=row.pk)
        self.state(match, link, quarantined_at=self.now, quarantine_reason='review')
        with self.assertRaises(OddsProvenanceConflict):
            save_odds_observation(link, dict(fixture_id=link.external_id, kickoff=match.start_timestamp,
                captured_at=self.now, hours_to_kickoff=7, available=True, raw_data={'response': [{}]}))
        self.assertEqual(ApiFootballOddsSnapshot.objects.values().get(pk=row.pk), original)

    def test_borrowed_capacity_resumes_nearest_partial_before_later_retry(self):
        match, urgent = self.make_fixture(7)
        self.placeholder(match, urgent)
        _, first = self.make_fixture(8)
        match, later = self.make_fixture(9)
        self.placeholder(match, later)
        pages = [{'paging': {'current': n, 'total': 3}, 'response': []} for n in (1, 2, 3)]
        client = FakeClient([coverage_response(odds=True), *pages[:2], {'response': []}, *pages, {'response': []}])
        result = self.collect('odds', client, max_requests=9)
        self.assertEqual([p['fixture'] for endpoint, p in client.calls if endpoint == 'odds'],
            [urgent.external_id, urgent.external_id, first.external_id,
             urgent.external_id, urgent.external_id, urgent.external_id, later.external_id])
        self.assertEqual(result['retry_attempted'], 2)
        self.assertEqual(result['borrowed_first_to_retry'], 4)
        self.assertEqual(result['api_requests'], 8)

    def test_cohort_gate_includes_carried_backlog_and_keeps_legacy(self):
        from data_collector.services.odds_diagnostics import a5_first_observation_gate
        activation = self.now-timedelta(hours=2)
        old, link = self.make_fixture(5)
        state = self.state(old, link)
        state.first_seen_at = activation-timedelta(days=1)
        state.save()
        exits = exited_window_metrics([], self.now, activation)
        self.assertEqual(exits['historical_without_first_observation'], 1)
        self.assertEqual(exits['post_a5_without_first_observation'], 0)
        self.assertEqual(a5_first_observation_gate(exits), 'NO-GO')  # No validated exits.
        entry = dict(match_id=old.pk, fixture_id=link.external_id,
                     kickoff=old.start_timestamp.isoformat(), coverage=True, requests=0)
        runs = [dict(started_at=activation.isoformat(), candidate_evidence=[entry])]
        exits = exited_window_metrics(runs, self.now, activation)
        self.assertEqual(exits['post_a5_without_first_observation'], 1)
        self.assertEqual(a5_first_observation_gate(exits), 'NO-GO')

    def test_new_durable_selection_survives_missing_journal(self):
        from data_collector.services.odds_diagnostics import a5_first_observation_gate
        match, link = self.make_fixture(5)
        state = self.state(match, link, attempt_started_at=self.now)
        exits = exited_window_metrics([], self.now, self.now)
        self.assertEqual(exits['cohorts']['post_a5']['exited_window_attempt_status_unknown'], 1)
        self.assertEqual(a5_first_observation_gate(exits), 'NO-GO')
        state.first_attempted_at = self.now
        state.save()
        exits = exited_window_metrics([], self.now, self.now)
        self.assertEqual(exits['cohorts']['post_a5']['exited_window_attempted_without_snapshot'], 1)
        self.assertEqual(a5_first_observation_gate(exits), 'NO-GO')

    def test_quarantine_reclassifies_without_erasing_fixture_evidence(self):
        from data_collector.services.odds_diagnostics import a5_first_observation_gate
        match, link = self.make_fixture(5)
        state = self.state(match, link)
        before = exited_window_metrics([], self.now, self.now)
        state.quarantined_at = self.now
        state.quarantine_reason = 'unexplained_schedule_discrepancy'
        state.save()
        after = exited_window_metrics([], self.now, self.now)
        self.assertEqual(before['historical_without_first_observation'], 1)
        self.assertEqual(after['historical_without_first_observation'], 0)
        self.assertEqual(after['cohorts']['post_a5']['exited_window_after_provenance_quarantine'], 1)
        self.assertEqual(before['exit_details'][0]['fixture_id'], after['exit_details'][0]['fixture_id'])
        self.assertEqual(a5_first_observation_gate(after), 'GO')

    def test_legacy_failure_does_not_block_observed_post_a5_success(self):
        from data_collector.services.odds_diagnostics import a5_first_observation_gate
        activation = self.now-timedelta(hours=1)
        match, link = self.make_fixture(5)
        legacy = self.state(match, link)
        legacy.first_seen_at = activation-timedelta(days=1)
        legacy.save()
        self.placeholder(*self.make_fixture(6))  # Exact lower boundary has not exited.
        match, link = self.make_fixture(5)
        self.state(match, link)
        self.placeholder(match, link)
        exits = exited_window_metrics([], self.now, activation)
        self.assertEqual(exits['historical_without_first_observation'], 1)
        self.assertEqual(exits['post_a5_without_first_observation'], 0)
        self.assertEqual(exits['cohorts']['post_a5']['exited_total'], 1)
        self.assertEqual(a5_first_observation_gate(exits), 'GO')
