"""Tests for fair and quota-bounded LIVE detail coverage."""
from contextlib import contextmanager
from unittest.mock import MagicMock, patch
from types import SimpleNamespace
from tempfile import TemporaryDirectory
from pathlib import Path
from datetime import datetime, timedelta, timezone
from unittest import mock

from django.test import SimpleTestCase, TestCase

from data_collector.api_football.live_all_service import (
    _detail_budget_allows,
    _adaptive_detail_slots,
    _live_detail_batch,
    _prematch_lineup_due,
    _prematch_lineups_due,
)
from data_collector.api_football.global_collector import GlobalApiFootballCollector
from football.models import Match, RawMatchData, Season, Team, Tournament


class FakeQuota:
    consumer = "match_center"
    limits = {"match_center": 650}

    def __init__(self, used, hold=None):
        self.used = used
        self.hold = hold

    @contextmanager
    def state(self):
        yield {
            "used": {"match_center": self.used},
            "quota_header_hold": self.hold,
        }


class FakeDetailWriter:
    _subresource_envelope = staticmethod(GlobalApiFootballCollector._subresource_envelope)

    def __init__(self):
        self.saved = []

    def _store_raw(self, match, data_type, packet):
        self.saved.append((data_type, packet))


class LiveDetailTests(SimpleTestCase):
    def test_round_robin_covers_all_fixtures(self):
        ids = [str(i) for i in range(100, 145)]
        start = datetime(2026, 10, 11, 19, 0, tzinfo=timezone.utc)
        groups = [
            _live_detail_batch(ids, start.replace(minute=minute), 20)
            for minute in (0, 3, 6)
        ]
        self.assertEqual(sorted(set(sum(groups, [])), key=int), ids)
        self.assertTrue(all(len(group) <= 20 for group in groups))

    def test_high_concurrency_details_get_bounded_fair_slots(self):
        # Forty-three current games can receive more than one detail call
        # per tick, without consuming the next score heartbeat reserve.
        self.assertEqual(_adaptive_detail_slots(43, 24, 2, True), 18)
        self.assertEqual(_adaptive_detail_slots(6, 24, 1, True), 3)
        self.assertEqual(_adaptive_detail_slots(1, 24, 1, True), 2)
        self.assertEqual(_adaptive_detail_slots(43, 24, 23, True), 1)
        self.assertEqual(_adaptive_detail_slots(43, 24, 24, True), 0)
        self.assertEqual(_adaptive_detail_slots(43, 24, 1, False), 0)
        self.assertEqual(_adaptive_detail_slots(0, 24, 1, True), 0)

    def test_budget_protects_future_heartbeat(self):
        now = datetime(2026, 10, 11, 19, 25, tzinfo=timezone.utc)
        self.assertTrue(_detail_budget_allows(FakeQuota(200), now))
        self.assertFalse(_detail_budget_allows(FakeQuota(630), now))
        self.assertFalse(_detail_budget_allows(FakeQuota(200, hold={"reason":"bad"}), now))

    def test_bulk_without_embedded_events_does_not_write_fake_empty_rows(self):
        writer = FakeDetailWriter()
        GlobalApiFootballCollector._store_detail_rows(
            writer, None, "123", {"fixture":{"id":123}},
        )
        self.assertEqual(
            [kind for kind, _ in writer.saved],
            [RawMatchData.DataType.FIXTURE],
        )

    def test_explicit_empty_events_can_record_a_real_negative_poll(self):
        writer = FakeDetailWriter()
        GlobalApiFootballCollector._store_detail_rows(
            writer, None, "123", {"fixture":{"id":123}, "events":[]},
        )
        self.assertEqual(
            [kind for kind, _ in writer.saved],
            [RawMatchData.DataType.FIXTURE, RawMatchData.DataType.EVENT],
        )

    def test_embedded_goal_is_saved(self):
        writer = FakeDetailWriter()
        goal = {"type":"Goal","time":{"elapsed":12}}
        GlobalApiFootballCollector._store_detail_rows(
            writer, None, "123", {"fixture":{"id":123}, "events":[goal]},
        )
        self.assertEqual(writer.saved[1][1]["response"], [goal])


class PersistedEventPreservationTests(TestCase):
    def test_empty_live_poll_never_erases_real_goal(self):
        league = Tournament.objects.create(name="Live Detail Test")
        season = Season.objects.create(tournament=league, name="2026")
        home = Team.objects.create(name="Home")
        away = Team.objects.create(name="Away")
        match = Match.objects.create(
            home_team=home, away_team=away, tournament=league,
            season=season, start_timestamp=datetime(2026,10,11,19,0,tzinfo=timezone.utc),
            status="live",
        )
        goal = {"time":{"elapsed":15},"type":"Goal"}
        source = {
            "response":[goal], "get":"fixtures/events",
            "parameters":{"fixture":"123"}, "results":1, "errors":[],
        }
        GlobalApiFootballCollector._store_raw(
            match, RawMatchData.DataType.EVENT, source,
        )
        empty = dict(source, response=[], results=0)
        GlobalApiFootballCollector._store_raw(
            match, RawMatchData.DataType.EVENT, empty,
        )
        stored = RawMatchData.objects.get(
            match=match, provider="api_football", data_type="event",
        )
        self.assertEqual(stored.data["response"], [goal])


class PrematchLineupSchedulingTests(TestCase):
    """Real DB ledger, no upstream HTTP, no production writes."""

    def setUp(self):
        from football.models import ExternalMatchId
        self.now = datetime(2026, 10, 17, 11, 0, tzinfo=timezone.utc)
        tournament = Tournament.objects.create(name="Prematch XI Test")
        season = Season.objects.create(tournament=tournament, name="2026")
        home = Team.objects.create(name="Home")
        away = Team.objects.create(name="Away")
        self.match = Match.objects.create(
            home_team=home, away_team=away, tournament=tournament,
            season=season, start_timestamp=self.now + timedelta(minutes=60),
            status="scheduled",
        )
        self.link = ExternalMatchId.objects.create(
            match=self.match, provider="api_football", external_id="1557430",
        )

    def test_window_starts_at_t_minus_75_and_excludes_kickoff(self):
        for minutes, eligible in ((76, False), (75, True), (60, True),
                                  (1, True), (0, False)):
            with self.subTest(minutes=minutes):
                self.match.start_timestamp = self.now + timedelta(minutes=minutes)
                self.match.save(update_fields=["start_timestamp"])
                found = _prematch_lineup_due([self.link], self.now)
                self.assertEqual(bool(found), eligible)

    def test_recent_empty_request_waits_ten_minutes(self):
        from provider_data.models import Provider, ProviderRawSnapshot

        provider = Provider.objects.create(
            slug="api_football", name="API-Football",
        )
        ProviderRawSnapshot.objects.create(
            provider=provider, external_match_id=self.link.external_id,
            capability="lineups", phase="prematch", endpoint="fixtures/lineups",
            fetched_at=self.now - timedelta(minutes=5),
            payload={"response": []},
        )
        self.assertIsNone(_prematch_lineup_due([self.link], self.now))
        self.assertEqual(
            _prematch_lineup_due([self.link], self.now + timedelta(minutes=6)),
            self.link,
        )

    def test_both_eleven_starters_stop_polling_not_partial_lineups(self):
        raw = RawMatchData.objects.create(
            match=self.match, provider="api_football", data_type="lineups",
            data={"response": [
                {"team": {"id": 1}, "startXI": [{}] * 10},
                {"team": {"id": 2}, "startXI": [{}] * 11},
            ]},
        )
        RawMatchData.objects.filter(pk=raw.pk).update(
            fetched_at=self.now - timedelta(minutes=11),
        )
        self.assertEqual(_prematch_lineup_due([self.link], self.now), self.link)

        RawMatchData.objects.filter(pk=raw.pk).update(
            data={"response": [
                {"team": {"id": 1}, "startXI": [{}] * 11},
                {"team": {"id": 2}, "startXI": [{}] * 11},
            ]},
        )
        self.assertIsNone(_prematch_lineup_due([self.link], self.now))

    def test_score_recovery_precedes_bounded_xi_queue(self):
        from data_collector.api_football import live_all_service
        source = Path(live_all_service.__file__).read_text(encoding="utf-8")
        self.assertLess(
            source.index("if batch and collector.quota_available()"),
            source.index("prematch_due = _prematch_lineups_due(links, now)"),
        )
        self.assertIn("prematch_slots = min(\n            20,", source)
        self.assertIn("capacity.details_allowed", source)
        self.assertIn("collector.quota_available()", source)

    def test_all_eligible_matches_are_sorted_and_not_limited_to_one(self):
        from football.models import ExternalMatchId
        links = [self.link]
        for n in range(1, 15):
            home = Team.objects.create(name=f"Home{n}")
            away = Team.objects.create(name=f"Away{n}")
            match = Match.objects.create(
                home_team=home, away_team=away,
                tournament=self.match.tournament, season=self.match.season,
                start_timestamp=self.now + timedelta(minutes=61 + n),
                status="scheduled",
            )
            links.append(ExternalMatchId.objects.create(
                match=match, provider="api_football", external_id=str(2000+n),
            ))
        due = _prematch_lineups_due(list(reversed(links)), self.now)
        self.assertEqual(len(due), 15)
        self.assertEqual(due[0].match_id, self.link.match_id)
        self.assertEqual(_prematch_lineup_due(links, self.now), self.link)

    def test_twenty_prematch_requests_per_cycle_without_upstream_http(self):
        from football.models import ExternalMatchId
        from provider_data.models import ProviderRawSnapshot, ObservationPhase
        from data_collector.api_football.live_all_service import run_live_all

        links = [self.link]
        for n in range(1, 25):
            home = Team.objects.create(name=f"H{n}")
            away = Team.objects.create(name=f"A{n}")
            match = Match.objects.create(
                home_team=home, away_team=away,
                tournament=self.match.tournament, season=self.match.season,
                start_timestamp=self.now + timedelta(minutes=60),
                status="scheduled",
            )
            links.append(ExternalMatchId.objects.create(
                match=match, provider="api_football", external_id=str(210000+n),
            ))
        collector = MagicMock()
        collector.client.quota.consumer = "match_center"
        collector.client.request_count = 0
        collector.client.daily_remaining = 74000
        collector.BATCH_SIZE = 20
        collector.quota_available.return_value = True

        packet = {"response": [
            {"team": {"id": 1}, "startXI": [{}] * 11},
            {"team": {"id": 2}, "startXI": [{}] * 11},
        ]}
        def request(endpoint, params, *, use_cache=False):
            self.assertEqual(endpoint, "fixtures/lineups")
            self.assertFalse(use_cache)
            collector.client.request_count += 1
            return packet
        collector._request.side_effect = request

        day = SimpleNamespace(
            day="2026-10-17", peak_simultaneous=20,
            fixtures=50, busy_slots=80,
        )
        capacity = SimpleNamespace(
            today=day, tomorrow=day,
            remaining_calls=10000, heartbeat_minutes=2,
            reserved_heartbeats=200, details_allowed=True,
        )
        with (
            patch(
                "data_collector.api_football.live_all_service.GlobalApiFootballCollector",
                return_value=collector,
            ),
            patch(
                "data_collector.api_football.live_all_service.plan_capacity",
                return_value=capacity,
            ),
            patch(
                "data_collector.api_football.live_all_service.linked_fixture_rows",
                return_value=[],
            ),
            patch(
                "data_collector.api_football.live_all_service._detail_budget_allows",
                return_value=True,
            ),
        ):
            run_live_all(
                links=links, now=self.now,
                options={
                    "max_requests": 24, "request_interval": 0,
                    "daily_reserve": 500, "max_fixtures": 20,
                },
                final_statuses=("finished", "cancelled"),
                log=lambda *_: None,
            )

        self.assertEqual(collector.client.request_count, 20)
        self.assertEqual(collector._store_raw.call_count, 20)
        self.assertEqual(
            ProviderRawSnapshot.objects.filter(
                capability="lineups", phase=ObservationPhase.PREMATCH,
                collector_version="match_center_prematch_xi_v2",
            ).count(), 20,
        )


class VerifiedLargeQuotaTests(SimpleTestCase):
    def test_6500_live_quota_requires_verified_75k_plan(self):
        import json
        import os
        from data_collector.api_football.quota import DailyQuota, QuotaPaused

        with TemporaryDirectory() as temp, mock.patch.dict(
            os.environ, {"API_FOOTBALL_DAILY_LIMIT": "75000"}
        ):
            quota = DailyQuota(
                Path(temp) / "quota.json", "match_center",
                {"match_center": 6500},
            )
            with quota.state() as state:
                state["remaining"] = 74000
            with self.assertRaises(QuotaPaused) as stopped:
                quota.charge(500)
            self.assertEqual(stopped.exception.reason, "provider_tier_unverified")
            with quota.state() as state:
                state["confirmed_api_limit"] = 75000
                state["quota_status_baselined_day"] = datetime.now(timezone.utc).date().isoformat()
            quota.charge(500)
            with quota.state() as state:
                self.assertEqual(state["used"]["match_center"], 1)
                self.assertEqual(state["remaining"], 73999)
                state["used"]["match_center"] = 6500
            with self.assertRaises(QuotaPaused) as capped:
                quota.charge(500)
            self.assertEqual(capped.exception.reason, "consumer_daily_budget")

    def test_existing_7500_day_rebaselines_only_after_verified_75k_status(self):
        import os
        from scripts.api_football_quota_reconcile import baseline_once
        from data_collector.api_football.quota import DailyQuota

        with TemporaryDirectory() as temp, mock.patch.dict(
            os.environ, {"API_FOOTBALL_DAILY_LIMIT": "75000"}
        ):
            quota = DailyQuota(
                Path(temp) / "quota.json", "match_center",
                {"match_center": 6500},
            )
            day = datetime.now(timezone.utc).date().isoformat()
            with quota.state() as state:
                state["remaining"] = 6000
                state["quota_status_baselined_day"] = day
            calls = []
            def status():
                calls.append(True)
                return {
                    "response": {
                        "subscription": {"active": True},
                        "requests": {"limit_day": 75000, "current": 800},
                    },
                    "errors": [],
                }
            result, remaining = baseline_once(quota, status)
            self.assertEqual(result, "BASELINED")
            self.assertEqual(remaining, 74200)
            self.assertEqual(len(calls), 1)
            with quota.state() as state:
                self.assertEqual(state["confirmed_api_limit"], 75000)
                self.assertEqual(state["quota_status_baselined_day"], day)
