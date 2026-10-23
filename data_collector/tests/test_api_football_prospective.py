from datetime import date, timedelta
from io import StringIO
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from data_collector.api_football.client import ApiFootballClient
from data_collector.api_football.prospective import (
    FixtureNoLongerProspective,
    save_odds_observation,
    ProspectiveCollectionPaused,
    ProspectiveContextCollector,
)
from data_collector.services.telegram_reports import (
    historical_archive_progress,
)
from data_collector.models import ApiFootballHistoricalCursor
from football.models import (
    ExternalMatchId,
    ExternalProvider,
    ExternalSeasonId,
    Match,
    Season,
    Team,
    Tournament,
)
from predictions.models import (
    ApiFootballInjurySnapshot,
    ApiFootballOddsSnapshot,
    ApiFootballOddsCollectionState,
)


def coverage_response(**coverage):
    return {
        "paging": {"current": 1, "total": 1},
        "response": [
            {
                "league": {"id": 39},
                "seasons": [
                    {
                        "year": 2026,
                        "coverage": coverage,
                    }
                ],
            }
        ],
    }


class FakeClient:
    def __init__(self, responses=(), daily_remaining=None):
        self.responses = list(responses)
        self.daily_remaining = daily_remaining
        self.request_count = 0
        self.daily_reserve = None
        self.calls = []
        self.closed = False

    def get(
        self,
        endpoint,
        params,
        use_cache=False,
        before_request=None,
    ):
        if before_request:
            before_request()
        self.calls.append((endpoint, dict(params)))
        self.request_count += 1
        if not self.responses:
            raise AssertionError("Unexpected mocked API request")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def close(self):
        self.closed = True


class DecrementingQuotaFakeClient(FakeClient):
    def get(self, *args, **kwargs):
        response = super().get(*args, **kwargs)
        self.daily_remaining -= 1
        return response


class ProspectiveCollectorTestBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.tournament = Tournament.objects.create(name="Premier League")
        cls.season = Season.objects.create(
            tournament=cls.tournament,
            name="2026/27",
        )
        cls.home = Team.objects.create(name="Home")
        cls.away = Team.objects.create(name="Away")
        ExternalSeasonId.objects.create(
            season=cls.season,
            provider=ExternalProvider.API_FOOTBALL,
            external_id="39:2026",
        )

    def setUp(self):
        self.now = timezone.now()
        self.fixture_counter = 1000

    def make_fixture(self, hours=24):
        self.fixture_counter += 1
        match = Match.objects.create(
            home_team=self.home,
            away_team=self.away,
            tournament=self.tournament,
            season=self.season,
            start_timestamp=self.now + timedelta(hours=hours),
            status="scheduled",
        )
        link = ExternalMatchId.objects.create(
            match=match,
            provider=ExternalProvider.API_FOOTBALL,
            external_id=str(self.fixture_counter),
        )
        return match, link

    def collect(self, kind, client, **kwargs):
        collector = ProspectiveContextCollector(
            kind=kind,
            hours_min=kwargs.pop("hours_min", 6),
            hours_max=kwargs.pop("hours_max", 30),
            max_requests=kwargs.pop("max_requests", 1200),
            request_interval=0.25,
            daily_reserve=kwargs.pop("daily_reserve", 100),
            client=client,
            now=self.now,
            logger=lambda _message: None,
            error_logger=lambda _message: None,
            **kwargs,
        )
        return collector.run()



class SparseProspectiveCandidateTests(ProspectiveCollectorTestBase):
    """Fetch the metadata needed for T24 without loading huge fixture JSON."""

    def test_select_related_match_defers_raw_and_does_not_join_season(self):
        match, _ = self.make_fixture(hours=24)
        Match.objects.filter(pk=match.pk).update(
            raw_data={"large_payload": "x" * 100_000},
        )
        collector = ProspectiveContextCollector(
            kind="odds", client=FakeClient(), now=self.now,
        )
        query = collector._candidate_links()
        matches = list(query.iterator(chunk_size=256))
        self.assertEqual(len(matches), 1)
        selected = matches[0]
        self.assertEqual(selected.match_id, match.pk)
        self.assertEqual(selected.match.start_timestamp, match.start_timestamp)
        self.assertEqual(selected.match.season_id, self.season.pk)
        self.assertIn("raw_data", selected.match.get_deferred_fields())
        self.assertNotIn("season", selected.match._state.fields_cache)

    def test_sparse_link_keeps_source_identity(self):
        _, original = self.make_fixture(hours=24)
        collector = ProspectiveContextCollector(
            kind="odds", client=FakeClient(), now=self.now,
        )
        (selected,) = list(collector._candidate_links().iterator(chunk_size=256))
        self.assertEqual(selected.external_id, original.external_id)
        self.assertEqual(selected.provider, ExternalProvider.API_FOOTBALL)


class InjuryProspectiveCollectorTests(ProspectiveCollectorTestBase):
    def test_only_fixture_inside_window_is_candidate(self):
        inside, _ = self.make_fixture(hours=24)
        self.make_fixture(hours=5.99)
        self.make_fixture(hours=30.01)
        self.make_fixture(hours=-1)
        client = FakeClient([
            coverage_response(injuries=True),
            {"response": []},
        ])

        result = self.collect("injuries", client)

        self.assertEqual(result["candidates"], 1)
        self.assertTrue(
            ApiFootballInjurySnapshot.objects.filter(match=inside).exists()
        )
        self.assertEqual(len(client.calls), 2)

    def test_started_fixture_forbids_network(self):
        self.make_fixture(hours=-0.01)
        client = FakeClient()

        result = self.collect(
            "injuries",
            client,
            hours_min=0,
        )

        self.assertEqual(result["candidates"], 0)
        self.assertEqual(client.calls, [])

    def test_coverage_false_skips_endpoint_request(self):
        self.make_fixture()
        client = FakeClient([coverage_response(injuries=False)])

        result = self.collect("injuries", client)

        self.assertEqual(result["coverage_skipped"], 1)
        self.assertEqual(client.calls, [("leagues", {})])

    def test_empty_response_creates_unavailable_snapshot(self):
        match, _ = self.make_fixture()
        raw = {"results": 0, "response": []}
        client = FakeClient([
            coverage_response(injuries=True),
            raw,
        ])

        result = self.collect("injuries", client)
        snapshot = ApiFootballInjurySnapshot.objects.get(match=match)

        self.assertEqual(result["empty"], 1)
        self.assertFalse(snapshot.available)
        self.assertEqual(snapshot.injury_count, 0)
        self.assertEqual(snapshot.raw_data, raw)

    def test_nonempty_response_saves_full_raw_and_count(self):
        match, _ = self.make_fixture()
        raw = {
            "results": 2,
            "response": [{"player": {"id": 1}}, {"player": {"id": 2}}],
        }
        client = FakeClient([
            coverage_response(injuries=True),
            raw,
        ])

        self.collect("injuries", client)
        snapshot = ApiFootballInjurySnapshot.objects.get(match=match)

        self.assertTrue(snapshot.available)
        self.assertEqual(snapshot.injury_count, 2)
        self.assertEqual(snapshot.raw_data, raw)
        self.assertLess(snapshot.captured_at, snapshot.kickoff)
        self.assertAlmostEqual(
            snapshot.hours_to_kickoff,
            (snapshot.kickoff - snapshot.captured_at).total_seconds() / 3600,
            places=6,
        )

    def test_existing_unavailable_snapshot_uses_no_network(self):
        match, link = self.make_fixture()
        ApiFootballInjurySnapshot.objects.create(
            match=match,
            fixture_id=link.external_id,
            kickoff=match.start_timestamp,
            hours_to_kickoff=24,
            available=False,
            injury_count=0,
            raw_data={"response": []},
        )
        client = FakeClient()

        result = self.collect("injuries", client)

        self.assertEqual(result["existing_skipped"], 1)
        self.assertEqual(client.calls, [])

    def test_reserve_boundary_is_normal_stop_without_network(self):
        self.make_fixture()
        client = FakeClient(daily_remaining=100)

        result = self.collect("injuries", client)

        self.assertEqual(result["stop_reason"], "daily_reserve")
        self.assertEqual(result["api_requests"], 0)
        self.assertEqual(client.calls, [])

    def test_second_run_does_not_duplicate_or_request(self):
        self.make_fixture()
        first = FakeClient([
            coverage_response(injuries=True),
            {"response": []},
        ])
        self.collect("injuries", first)
        second = FakeClient()

        result = self.collect("injuries", second)

        self.assertEqual(ApiFootballInjurySnapshot.objects.count(), 1)
        self.assertEqual(result["existing_skipped"], 1)
        self.assertEqual(second.calls, [])

    def test_malformed_fixture_does_not_corrupt_next_fixture(self):
        first, _ = self.make_fixture(hours=12)
        second, _ = self.make_fixture(hours=13)
        client = FakeClient([
            coverage_response(injuries=True),
            {"response": "not-a-list"},
            {"response": [{"player": {"id": 2}}]},
        ])

        result = self.collect("injuries", client)

        self.assertEqual(result["failed"], 1)
        self.assertFalse(
            ApiFootballInjurySnapshot.objects.filter(match=first).exists()
        )
        self.assertTrue(
            ApiFootballInjurySnapshot.objects.filter(match=second).exists()
        )

    def test_max_requests_hard_cap_includes_coverage(self):
        self.make_fixture()
        client = FakeClient([coverage_response(injuries=True)])

        result = self.collect("injuries", client, max_requests=1)

        self.assertEqual(result["stop_reason"], "max_requests")
        self.assertEqual(result["api_requests"], 1)
        self.assertEqual(ApiFootballInjurySnapshot.objects.count(), 0)


class OddsProspectiveCollectorTests(ProspectiveCollectorTestBase):
    def test_coverage_false_skips_odds_request(self):
        self.make_fixture()
        client = FakeClient([coverage_response(odds=False)])

        result = self.collect("odds", client)

        self.assertEqual(result["coverage_skipped"], 1)
        self.assertEqual(client.calls, [("leagues", {})])

    def test_empty_response_creates_unavailable_snapshot(self):
        match, _ = self.make_fixture()
        raw = {
            "paging": {"current": 1, "total": 1},
            "response": [],
        }
        client = FakeClient([coverage_response(odds=True), raw])

        self.collect("odds", client)
        snapshot = ApiFootballOddsSnapshot.objects.get(match=match)

        self.assertFalse(snapshot.available)
        self.assertEqual(snapshot.bookmaker_count, 0)
        self.assertEqual(snapshot.bet_count, 0)
        self.assertEqual(snapshot.raw_data, raw)
        self.assertEqual(ApiFootballOddsSnapshot.objects.count(), 1)
        self.assertEqual(snapshot.fixture_id, ExternalMatchId.objects.get(
            match=match, provider=ExternalProvider.API_FOOTBALL
        ).external_id)
        self.assertEqual(snapshot.kickoff, match.start_timestamp)
        self.assertLess(snapshot.captured_at, snapshot.kickoff)
        self.assertEqual(snapshot.hours_to_kickoff, (
            snapshot.kickoff - snapshot.captured_at
        ).total_seconds() / 3600)

    def test_counts_raw_and_source_update_are_saved(self):
        match, _ = self.make_fixture()
        raw = {
            "paging": {"current": 1, "total": 1},
            "response": [
                {
                    "update": "2026-09-02T08:15:30+00:00",
                    "bookmakers": [
                        {
                            "id": 1,
                            "name": "One",
                            "bets": [
                                {"id": 1, "values": [{"value": "Home"}]},
                                {"id": 5, "values": [{"value": "Over"}]},
                            ],
                        },
                        {
                            "id": 2,
                            "name": "Two",
                            "bets": [{"id": 1, "values": []}],
                        },
                    ],
                }
            ],
        }
        client = FakeClient([coverage_response(odds=True), raw])

        result = self.collect("odds", client)
        snapshot = ApiFootballOddsSnapshot.objects.get(match=match)

        self.assertTrue(snapshot.available)
        self.assertEqual(snapshot.bookmaker_count, 2)
        self.assertEqual(snapshot.bet_count, 3)
        self.assertEqual(result["bookmakers_captured"], 2)
        self.assertEqual(result["bet_blocks_captured"], 3)
        self.assertEqual(snapshot.raw_data, raw)
        self.assertEqual(
            snapshot.source_updated_at.isoformat(),
            "2026-09-02T08:15:30+00:00",
        )

    def test_malformed_update_is_ignored_safely(self):
        match, _ = self.make_fixture()
        raw = {
            "response": [
                {
                    "update": "not-a-date",
                    "bookmakers": [],
                }
            ]
        }
        client = FakeClient([coverage_response(odds=True), raw])

        self.collect("odds", client)

        self.assertIsNone(
            ApiFootballOddsSnapshot.objects.get(match=match).source_updated_at
        )

    def test_pagination_fetches_and_preserves_every_page(self):
        match, link = self.make_fixture()
        first_page = {
            "paging": {"current": 1, "total": 2},
            "response": [
                {
                    "update": "2026-09-02T08:00:00Z",
                    "bookmakers": [
                        {"id": 1, "name": "One", "bets": [{"id": 1}]}
                    ],
                }
            ],
        }
        second_page = {
            "paging": {"current": 2, "total": 2},
            "response": [
                {
                    "update": "2026-09-02T09:00:00Z",
                    "bookmakers": [
                        {"id": 2, "name": "Two", "bets": [{"id": 1}]},
                        {"id": 1, "name": "One", "bets": [{"id": 5}]},
                    ],
                }
            ],
        }
        client = FakeClient([
            coverage_response(odds=True),
            first_page,
            second_page,
        ])

        self.collect("odds", client)
        snapshot = ApiFootballOddsSnapshot.objects.get(match=match)

        self.assertEqual(
            client.calls,
            [
                ("leagues", {}),
                ("odds", {"fixture": link.external_id}),
                ("odds", {"fixture": link.external_id, "page": 2}),
            ],
        )
        self.assertEqual(snapshot.raw_data["pages"], [first_page, second_page])
        self.assertEqual(snapshot.raw_data["pagination"]["pages_captured"], 2)
        self.assertEqual(snapshot.bookmaker_count, 2)
        self.assertEqual(snapshot.bet_count, 3)
        self.assertEqual(
            snapshot.source_updated_at.isoformat(),
            "2026-09-02T09:00:00+00:00",
        )

    def test_quota_pause_discards_partial_pages_and_retries_fixture(self):
        match, link = self.make_fixture()
        pages = [
            {
                "paging": {"current": page_number, "total": 3},
                "response": [
                    {
                        "bookmakers": [
                            {
                                "id": page_number,
                                "name": f"Bookmaker {page_number}",
                                "bets": [{"id": page_number}],
                            }
                        ]
                    }
                ],
            }
            for page_number in range(1, 4)
        ]

        paused_client = DecrementingQuotaFakeClient(
            [coverage_response(odds=True), pages[0], pages[1]],
            daily_remaining=103,
        )
        paused = self.collect("odds", paused_client, daily_reserve=100)

        self.assertEqual(paused["stop_reason"], "daily_reserve")
        self.assertEqual(paused["api_requests"], 3)
        self.assertEqual(
            paused_client.calls,
            [
                ("leagues", {}),
                ("odds", {"fixture": link.external_id}),
                ("odds", {"fixture": link.external_id, "page": 2}),
            ],
        )
        self.assertFalse(
            ApiFootballOddsSnapshot.objects.filter(match=match).exists()
        )

        reset_client = DecrementingQuotaFakeClient(
            [coverage_response(odds=True), *pages],
            daily_remaining=104,
        )
        completed = self.collect("odds", reset_client, daily_reserve=100)

        self.assertEqual(completed["candidates"], 1)
        self.assertEqual(completed["created"], 1)
        self.assertEqual(completed["stop_reason"], "completed")
        self.assertEqual(
            reset_client.calls,
            [
                ("leagues", {}),
                ("odds", {"fixture": link.external_id}),
                ("odds", {"fixture": link.external_id, "page": 2}),
                ("odds", {"fixture": link.external_id, "page": 3}),
            ],
        )
        self.assertEqual(ApiFootballOddsSnapshot.objects.count(), 1)
        snapshot = ApiFootballOddsSnapshot.objects.get(match=match)
        self.assertEqual(snapshot.raw_data["pages"], pages)
        self.assertEqual(snapshot.raw_data["pagination"]["pages_captured"], 3)

    def test_existing_snapshot_and_reserve_boundary_use_no_network(self):
        match, link = self.make_fixture()
        ApiFootballOddsSnapshot.objects.create(
            match=match,
            fixture_id=link.external_id,
            kickoff=match.start_timestamp,
            hours_to_kickoff=24,
            raw_data={"response": []},
            available=True,
        )
        existing_client = FakeClient()

        existing = self.collect("odds", existing_client)

        self.assertEqual(existing["existing_skipped"], 1)
        self.assertEqual(existing_client.calls, [])

        ApiFootballOddsSnapshot.objects.all().delete()
        reserve_client = FakeClient(daily_remaining=100)
        reserve = self.collect("odds", reserve_client)
        self.assertEqual(reserve["stop_reason"], "daily_reserve")
        self.assertEqual(reserve_client.calls, [])


class OddsUnavailableRetryTests(ProspectiveCollectorTestBase):
    empty_raw = {"response": []}

    def placeholder(self, hours=24):
        match, link = self.make_fixture(hours)
        snapshot = ApiFootballOddsSnapshot.objects.create(
            match=match, fixture_id=link.external_id,
            kickoff=match.start_timestamp,
            captured_at=match.start_timestamp - timedelta(hours=25),
            hours_to_kickoff=25, raw_data=self.empty_raw,
        )
        return link, snapshot

    def success(self, link):
        return {"response": [{
            "fixture": {"id": int(link.external_id), "date": link.match.start_timestamp.isoformat()},
            "update": self.now.isoformat(),
            "bookmakers": [{"id": 1, "bets": [{"id": 1, "values": [{"value": "Home", "odd": "2.1"}]}]}],
        }]}

    def stored(self, snapshot):
        return ApiFootballOddsSnapshot.objects.values().get(pk=snapshot.pk)

    def test_repeated_empty_preserves_first_observation_and_remains_retryable(self):
        link, snapshot = self.placeholder()
        original = self.stored(snapshot)
        for _ in range(2):
            ApiFootballOddsCollectionState.objects.update(last_attempt_at=self.now-timedelta(hours=8), attempt_started_at=None)
            client = FakeClient([coverage_response(odds=True), self.empty_raw])
            result = self.collect("odds", client)
            self.assertEqual(client.calls[-1], ("odds", {"fixture": link.external_id}))
            self.assertEqual(result["retry_candidates"], 1)
            self.assertEqual(result["retry_attempted"], 1)
            self.assertEqual(result["retry_still_empty"], 1)
            self.assertEqual(result["created"], 0)
            self.assertEqual(self.stored(snapshot), original)
            self.assertEqual(ApiFootballOddsSnapshot.objects.count(), 1)

    def test_promote_same_row_then_terminal_on_repeated_runs(self):
        link, snapshot = self.placeholder()
        raw = self.success(link)
        with patch("data_collector.api_football.prospective.timezone.now", return_value=self.now):
            result = self.collect("odds", FakeClient([coverage_response(odds=True), raw]))
        snapshot.refresh_from_db()
        self.assertTrue(snapshot.available)
        self.assertEqual(snapshot.captured_at, self.now)
        self.assertEqual(snapshot.hours_to_kickoff, 24)
        self.assertEqual(snapshot.raw_data, raw)
        self.assertEqual(snapshot.source_updated_at, self.now)
        self.assertEqual((snapshot.bookmaker_count, snapshot.bet_count), (1, 1))
        self.assertEqual(result["retry_promoted"], 1)
        self.assertEqual(result["created"], 0)
        original = self.stored(snapshot)
        for _ in range(2):
            client = FakeClient()
            result = self.collect("odds", client)
            self.assertEqual(client.calls, [])
            self.assertEqual(result["successful_existing_skipped"], 1)
            self.assertEqual(self.stored(snapshot), original)
        self.assertEqual(ApiFootballOddsSnapshot.objects.count(), 1)

    def test_first_success_is_immutable(self):
        match, link = self.make_fixture()
        self.collect("odds", FakeClient([coverage_response(odds=True), self.success(link)]))
        snapshot = ApiFootballOddsSnapshot.objects.get(match=match)
        original = self.stored(snapshot)
        client = FakeClient()
        self.collect("odds", client)
        self.assertEqual(client.calls, [])
        self.assertEqual(self.stored(snapshot), original)

    def test_unavailable_injury_remains_terminal(self):
        match, _ = self.make_fixture()
        self.collect("injuries", FakeClient([coverage_response(injuries=True), self.empty_raw]))
        original = ApiFootballInjurySnapshot.objects.values().get(match=match)
        client = FakeClient()
        self.collect("injuries", client)
        self.assertEqual(client.calls, [])
        self.assertEqual(ApiFootballInjurySnapshot.objects.values().get(match=match), original)

    def test_outside_window_placeholders_never_request(self):
        for hours in (-1, 5.99, 30.01):
            self.placeholder(hours)
        client = FakeClient()
        result = self.collect("odds", client)
        self.assertEqual(result["retry_candidates"], 0)
        self.assertEqual(client.calls, [])

    def test_retry_budget_and_reserve(self):
        _, snapshot = self.placeholder()
        original = self.stored(snapshot)
        for options, remaining, reason in (
            ({"max_requests": 1}, None, "max_requests"),
            ({"daily_reserve": 100}, 101, "daily_reserve"),
        ):
            client = (FakeClient([coverage_response(odds=True)]) if remaining is None
                      else DecrementingQuotaFakeClient([coverage_response(odds=True)], daily_remaining=remaining))
            result = self.collect("odds", client, **options)
            self.assertEqual(result["stop_reason"], reason)
            self.assertEqual(result["retry_attempted"], 0)
            self.assertEqual(client.calls, [("leagues", {})])
            self.assertEqual(self.stored(snapshot), original)

    def test_paginated_retry_and_partial_quota_pause(self):
        link, snapshot = self.placeholder()
        original = self.stored(snapshot)
        pages = [dict(self.success(link), paging={"current": n, "total": 2}) for n in (1, 2)]
        for options, remaining in (({"max_requests": 2}, None), ({"daily_reserve": 100}, 102)):
            ApiFootballOddsCollectionState.objects.update(last_attempt_at=self.now-timedelta(hours=8), attempt_started_at=None)
            client = (FakeClient([coverage_response(odds=True), pages[0]]) if remaining is None
                      else DecrementingQuotaFakeClient([coverage_response(odds=True), pages[0]], daily_remaining=remaining))
            result = self.collect("odds", client, **options)
            self.assertEqual(result["api_requests"], 2)
            self.assertEqual(result["retry_attempted"], 1)
            self.assertEqual(self.stored(snapshot), original)
        ApiFootballOddsCollectionState.objects.update(last_attempt_at=self.now-timedelta(hours=8), attempt_started_at=None)
        result = self.collect("odds", FakeClient([coverage_response(odds=True), *pages]))
        snapshot.refresh_from_db()
        self.assertEqual(snapshot.raw_data["pages"], pages)
        self.assertEqual(snapshot.raw_data["pagination"]["pages_captured"], 2)
        self.assertEqual(result["retry_promoted"], 1)
        self.assertEqual(snapshot.bet_count, 2)

    def observation(self, link):
        return dict(fixture_id=link.external_id, kickoff=link.match.start_timestamp,
                    captured_at=self.now, hours_to_kickoff=999, available=True,
                    raw_data=self.success(link), source_updated_at=self.now,
                    bookmaker_count=1, bet_count=1)

    def test_provenance_mismatch_fails_closed(self):
        link, snapshot = self.placeholder()
        original = self.stored(snapshot)
        for field, value in (("fixture_id", "wrong"), ("kickoff", snapshot.kickoff + timedelta(hours=1))):
            observation = self.observation(link)
            observation[field] = value
            with self.assertRaises(ValueError):
                save_odds_observation(link, observation)
            self.assertEqual(self.stored(snapshot), original)
        ExternalMatchId.objects.filter(pk=link.pk).update(match=self.make_fixture()[0])
        with self.assertRaises(ValueError):
            save_odds_observation(link, self.observation(link))
        self.assertEqual(self.stored(snapshot), original)

    def test_payload_identity_mismatch_fails_closed(self):
        link, snapshot = self.placeholder()
        original = self.stored(snapshot)
        raw = self.success(link)
        raw["response"][0]["fixture"]["id"] = 99999
        result = self.collect("odds", FakeClient([coverage_response(odds=True), raw]))
        self.assertEqual(result["failed"], 1)
        self.assertEqual(self.stored(snapshot), original)

    def test_promotion_requires_capture_strictly_before_kickoff(self):
        link, snapshot = self.placeholder()
        original = self.stored(snapshot)
        for offset in (0, 1):
            observation = self.observation(link)
            observation["captured_at"] = snapshot.kickoff + timedelta(seconds=offset)
            with self.assertRaises(FixtureNoLongerProspective):
                save_odds_observation(link, observation)
            self.assertEqual(self.stored(snapshot), original)

    def test_already_promoted_recheck_preserves_first_success(self):
        link, snapshot = self.placeholder()
        first = self.observation(link)
        _, outcome = save_odds_observation(link, first)
        self.assertEqual(outcome, "promoted")
        original = self.stored(snapshot)
        self.assertEqual(original["hours_to_kickoff"], 24)
        second = dict(first, captured_at=self.now + timedelta(minutes=1), raw_data={"different": True})
        _, outcome = save_odds_observation(link, second)
        self.assertEqual(outcome, "terminal")
        self.assertEqual(self.stored(snapshot), original)

    def test_success_during_fetch_wins_over_later_save(self):
        link, snapshot = self.placeholder()
        winner = self.observation(link)
        collector = ProspectiveContextCollector(kind="odds", client=FakeClient(), now=self.now)
        def fetch(_fixture):
            save_odds_observation(link, winner)
            return {"response": []}, []
        with patch.object(collector, "_request_all_odds_pages", side_effect=fetch):
            collector._collect_fixture(link)
        snapshot.refresh_from_db()
        self.assertEqual(snapshot.raw_data, winner["raw_data"])
        self.assertTrue(snapshot.available)
        self.assertEqual(collector.successful_existing_skipped, 1)


class FakeHttpResponse:
    status_code = 429
    text = ""

    def __init__(self):
        self.headers = {
            "x-ratelimit-requests-remaining": "100",
        }

    def json(self):
        return {"response": []}


class ProspectiveRetryGuardTests(SimpleTestCase):
    @patch("data_collector.api_football.client.time.sleep")
    def test_retry_is_checked_against_reserve(self, _sleep):
        with TemporaryDirectory() as cache_dir:
            client = ApiFootballClient(
                api_key="test-key",
                cache_dir=cache_dir,
                min_request_interval=0,
                max_retries=1,
            )
            client.daily_remaining = 101
            client.session.get = Mock(return_value=FakeHttpResponse())
            collector = ProspectiveContextCollector(
                kind="injuries",
                client=client,
                daily_reserve=100,
            )

            with self.assertRaises(ProspectiveCollectionPaused):
                collector._request("leagues", {})

            self.assertEqual(client.session.get.call_count, 1)
            self.assertEqual(client.request_count, 1)
            self.assertEqual(collector.stop_reason, "daily_reserve")
            client.close()


class ProspectiveCommandArgumentsTests(SimpleTestCase):
    def test_both_commands_accept_production_arguments(self):
        for name in (
            "collect_api_football_injuries",
            "collect_api_football_odds",
        ):
            with patch(
                "data_collector.management.commands._prospective_context."
                "ProspectiveContextCollector"
            ) as collector_class:
                collector_class.return_value.client.daily_remaining = None
                collector_class.return_value.run.return_value = {
                    "candidates": 0,
                    "created": 0,
                    "available": 0,
                    "empty": 0,
                    "retry_still_empty": 0,
                    "existing_skipped": 0,
                    "coverage_skipped": 0,
                    "failed": 0,
                    "api_requests": 0,
                    "daily_remaining": 100,
                    "daily_reserve": 100,
                    "stop_reason": "daily_reserve",
                    "snapshots_total": 0,
                    "available_total": 0,
                    "bookmakers_captured": 0,
                    "bet_blocks_captured": 0,
                }
                call_command(
                    name,
                    "--hours-min",
                    "6",
                    "--hours-max",
                    "30",
                    "--max-requests",
                    "1200",
                    "--request-interval",
                    "0.25",
                    "--daily-reserve",
                    "100",
                    stdout=StringIO(),
                )

                kwargs = collector_class.call_args.kwargs
                self.assertEqual(kwargs["hours_min"], 6)
                self.assertEqual(kwargs["hours_max"], 30)
                self.assertEqual(kwargs["max_requests"], 1200)
                self.assertEqual(kwargs["request_interval"], 0.25)
                self.assertEqual(kwargs["daily_reserve"], 100)


class HistoricalArchiveProgressTests(SimpleTestCase):
    def test_inclusive_archive_progress(self):
        cursor = SimpleNamespace(
            start_date=date(2026, 1, 1),
            end_date=date(2026, 1, 10),
            dates_completed=4,
            phase=ApiFootballHistoricalCursor.Phase.DISCOVERY,
        )

        self.assertEqual(
            historical_archive_progress(cursor),
            (10, 4, 6, 40.0),
        )

    def test_complete_cursor_is_always_100_percent(self):
        cursor = SimpleNamespace(
            start_date=date(2026, 1, 1),
            end_date=date(2026, 1, 10),
            dates_completed=3,
            phase=ApiFootballHistoricalCursor.Phase.COMPLETE,
        )

        self.assertEqual(
            historical_archive_progress(cursor),
            (10, 10, 0, 100.0),
        )
