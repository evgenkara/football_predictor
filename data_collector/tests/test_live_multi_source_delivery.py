"""End-to-end DB tests: dedicated LIVE detail, immutable RAW, verified identity."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone as django_timezone

from data_collector.api_football.global_collector import GlobalApiFootballCollector
from data_collector.api_football.live_capacity import forecast_day, plan_capacity, linked_fixture_rows
from data_collector.api_football.live_all_service import (
    _live_subresource_due,
    _live_statistics_due,
    _oldest_live_detail_batch,
    _batch_detail_supported,
    _next_live_detail,
    run_live_all,
)
from football.models import ExternalMatchId, Match, RawMatchData, Season, Team, Tournament
from provider_data.live_observations import record_live_observation
from provider_data.models import ProviderRawSnapshot, ProviderCapabilityCode


class LiveCapacityForecastTests(TestCase):
    def test_tomorrow_peak_detects_120_simultaneous_fixtures(self):
        now = django_timezone.now().astimezone(timezone.utc)
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        kickoff = midnight + timedelta(days=1, hours=15)
        rows = [(kickoff, "scheduled")] * 120
        plan = plan_capacity(rows, now=now, used=0, daily_cap=650)
        self.assertEqual(plan.tomorrow.peak_simultaneous, 120)
        self.assertEqual(plan.tomorrow.fixtures, 120)
        self.assertEqual(plan.tomorrow.busy_slots, 65)
        self.assertEqual(plan.today.peak_simultaneous, 0)
        self.assertEqual(plan.remaining_calls, 650)

    def test_quota_plan_protects_peak_hours_and_adapts_cadence(self):
        now = datetime(2026, 10, 12, 12, 0, tzinfo=timezone.utc)
        upcoming = now + timedelta(minutes=5)
        # 180 minutes with active fixtures via overlapping kickoffs.
        rows = [
            (upcoming + timedelta(minutes=40*i), "scheduled")
            for i in range(5)
        ]
        quiet = plan_capacity(rows, now=now, used=595, daily_cap=650, live_now=2)
        busy = plan_capacity(rows, now=now, used=595, daily_cap=650, live_now=100)
        self.assertIn(quiet.heartbeat_minutes, (4, 6))
        self.assertIn(busy.heartbeat_minutes, (2, 4))
        self.assertLessEqual(busy.heartbeat_minutes, quiet.heartbeat_minutes)
        self.assertFalse(quiet.details_allowed)
        self.assertLessEqual(quiet.reserved_heartbeats, quiet.remaining_calls)

    def test_forecast_ignores_terminal_fixtures(self):
        day = django_timezone.now().astimezone(timezone.utc).date()
        start = datetime(day.year, day.month, day.day, 15, tzinfo=timezone.utc)
        load = forecast_day([
            (start, "scheduled"), (start, "cancelled"), (start, "finished")
        ], day)
        self.assertEqual(load.peak_simultaneous, 1)
        self.assertEqual(load.fixtures, 1)

    def test_calendar_reads_only_mapped_matches(self):
        league = Tournament.objects.create(name="Tomorrow coverage")
        season = Season.objects.create(tournament=league, name="2026")
        home = Team.objects.create(name="Tomorrow home")
        away = Team.objects.create(name="Tomorrow away")
        now = django_timezone.now().astimezone(timezone.utc)
        tomorrow = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1, hours=16)
        mapped = Match.objects.create(
            tournament=league, season=season,
            home_team=home, away_team=away,
            start_timestamp=tomorrow, status="scheduled",
        )
        Match.objects.create(
            tournament=league, season=season,
            home_team=home, away_team=away,
            start_timestamp=tomorrow, status="scheduled",
        )
        ExternalMatchId.objects.create(
            match=mapped, provider="api_football", external_id="98442",
        )
        rows = linked_fixture_rows(now)
        self.assertEqual(rows, [(tomorrow, "scheduled")])


class LiveDetailDeliveryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        league = Tournament.objects.create(name="Fixture Coverage")
        season = Season.objects.create(tournament=league, name="2026")
        home = Team.objects.create(name="Alpha")
        away = Team.objects.create(name="Beta")
        cls.now = django_timezone.now()
        cls.match = Match.objects.create(
            tournament=league, season=season, home_team=home, away_team=away,
            start_timestamp=cls.now - timedelta(minutes=30), status="live",
        )
        ExternalMatchId.objects.create(
            match=cls.match, provider="api_football", external_id="876543",
        )
        cls.link = SimpleNamespace(
            match=cls.match, match_id=cls.match.pk, external_id="876543",
        )

    def _record(self, packet):
        return record_live_observation(
            provider_slug="api_football",
            provider_name="API-Football",
            match=self.match,
            external_match_id="876543",
            capability=ProviderCapabilityCode.EVENTS,
            endpoint="fixtures/events",
            parameters={"fixture": "876543"},
            payload=packet,
            collector_version="test_v1",
        )

    def test_snapshot_append_only_and_exact_identity(self):
        one = {"response": [{"type": "Goal", "time": {"elapsed": 12}}]}
        saved = self._record(one)
        self.assertIsNotNone(saved)
        self.assertIsNotNone(self._record(one))
        two = {"response": [{"type": "Goal", "time": {"elapsed": 14}}]}
        self.assertIsNotNone(self._record(two))
        rows = list(ProviderRawSnapshot.objects.order_by("pk"))
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0].payload, one)
        self.assertEqual(rows[1].payload, one)
        self.assertEqual(rows[2].payload, two)
        self.assertEqual(rows[0].external_match_id, "876543")
        self.assertEqual(rows[0].metadata["canonical_match_id"], self.match.pk)
        self.assertEqual(rows[0].content_sha256, rows[1].content_sha256)
        self.assertNotEqual(rows[1].content_sha256, rows[2].content_sha256)

    def test_unverified_identity_cannot_enter_append_only_raw(self):
        ExternalMatchId.objects.filter(match=self.match).delete()
        with self.assertRaises(ValueError):
            self._record({"response": [{"type": "Goal"}]})
        self.assertFalse(ProviderRawSnapshot.objects.exists())

    def test_bad_provider_response_never_persisted(self):
        with self.assertRaises(ValueError):
            self._record({"errors": {"token": "invalid"}, "response": []})
        self.assertFalse(ProviderRawSnapshot.objects.exists())

    def test_fair_event_refresh_and_lineup_detection(self):
        self.assertIs(
            _live_subresource_due(
                [self.link], self.now, RawMatchData.DataType.EVENT,
                interval_minutes=12, empty_minutes=15,
            ), self.link,
        )
        RawMatchData.objects.create(
            match=self.match, provider="api_football", data_type="event",
            data={"response": [{"type": "Goal"}]},
        )
        RawMatchData.objects.filter(
            match=self.match, data_type="event",
        ).update(fetched_at=self.now - timedelta(minutes=5))
        self.assertIsNone(_live_subresource_due(
            [self.link], self.now, RawMatchData.DataType.EVENT,
            interval_minutes=12, empty_minutes=15,
        ))
        self.assertIs(_next_live_detail([self.link], self.now)[0], self.link)

    def test_empty_statistics_observation_prevents_repeated_immediate_poll(self):
        record_live_observation(
            provider_slug="api_football",
            provider_name="API-Football",
            match=self.match,
            external_match_id="876543",
            capability=ProviderCapabilityCode.TEAM_MATCH_STATS,
            endpoint="fixtures/statistics",
            parameters={"fixture": "876543"},
            payload={"response": []},
            collector_version="test_v1",
        )
        self.assertIsNone(_live_statistics_due(
            [self.link], django_timezone.now(),
        ))

    def test_transient_empty_lineup_does_not_erase_real_lineup(self):
        lineup = {"response": [{
            "team": {"id": 101},
            "startXI": [{"player": {"id": 15, "name": "Keeper"}}],
        }]}
        GlobalApiFootballCollector._store_raw(
            self.match, RawMatchData.DataType.LINEUPS, lineup,
        )
        GlobalApiFootballCollector._store_raw(
            self.match, RawMatchData.DataType.LINEUPS, {"response": []},
        )
        saved = RawMatchData.objects.get(
            match=self.match, provider="api_football", data_type="lineups",
        )
        self.assertEqual(saved.data, lineup)

    def test_real_empty_event_reply_has_cooldown(self):
        GlobalApiFootballCollector._store_raw(
            self.match, RawMatchData.DataType.EVENT, {"response": []},
        )
        self.assertIsNone(_live_subresource_due(
            [self.link], self.now, RawMatchData.DataType.EVENT,
            interval_minutes=12, empty_minutes=15,
        ))

    def test_batch_probe_switches_to_dedicated_if_no_embedded_data(self):
        self.assertTrue(_batch_detail_supported(django_timezone.now()))
        record_live_observation(
            provider_slug="api_football", provider_name="API-Football",
            match=self.match, external_match_id="876543",
            capability=ProviderCapabilityCode.FIXTURES,
            endpoint="fixtures", parameters={"ids": "876543"},
            payload={"response": [{"fixture": {"id": 876543}}]},
            collector_version="match_center_live_batch_v1",
            metadata={"source_mode": "live_detail_batch", "batch_embedded": False},
        )
        self.assertFalse(_batch_detail_supported(django_timezone.now()))

    def test_batch_scheduler_prioritizes_oldest_unfetched_matches(self):
        league = self.match.tournament
        season = self.match.season
        home = self.match.home_team
        away = self.match.away_team
        links = [self.link]
        for n in range(44):
            fixture = Match.objects.create(
                tournament=league, season=season,
                home_team=home, away_team=away,
                status="live", start_timestamp=self.now,
            )
            links.append(SimpleNamespace(
                match=fixture, match_id=fixture.pk, external_id=str(900000+n),
            ))
        first = _oldest_live_detail_batch(links, self.now)
        self.assertEqual(len(first), 20)
        for eid in first:
            target = next(l for l in links if l.external_id == eid)
            ExternalMatchId.objects.get_or_create(
                match=target.match, provider="api_football", external_id=eid,
            )
            record_live_observation(
                provider_slug="api_football", provider_name="API-Football",
                match=target.match, external_match_id=eid,
                capability=ProviderCapabilityCode.FIXTURES,
                endpoint="fixtures", parameters={"ids": "-".join(first)},
                payload={"response": [{"fixture": {"id": int(eid)}}]},
                collector_version="match_center_live_batch_v1",
                metadata={"source_mode": "live_detail_batch", "batch_embedded": True},
            )
        second = _oldest_live_detail_batch(links, django_timezone.now())
        self.assertEqual(len(second), 20)
        self.assertFalse(set(first) & set(second))

    def test_one_spare_request_captures_actual_subresource(self):
        match, link, now = self.match, self.link, self.now

        class Quota:
            consumer = "match_center"
            limits = {"match_center": 650}

            @contextmanager
            def state(self):
                yield {
                    "used": {"match_center": 0},
                    "quota_header_hold": None,
                }

        class Client:
            quota = Quota()
            request_count = 0
            daily_remaining = 400

            def close(self):
                pass

        class Collector:
            BATCH_SIZE = 20

            def __init__(self):
                self.client = Client()

            def quota_available(self):
                return self.client.request_count < 2

            def _request(self, endpoint, params, use_cache=False):
                self.client.request_count += 1
                if endpoint == "fixtures":
                    row = {
                        "fixture": {"id": int(link.external_id)},
                        "goals": {"home": 0, "away": 0},
                    }
                    if params == {"live": "all"}:
                        return {"response": [row]}
                    if params == {"ids": link.external_id}:
                        return {"response": [{**row, "events": [{
                            "time": {"elapsed": 12}, "type": "Goal",
                            "team": {"id": 101},
                        }], "lineups": [], "statistics": []}]}
                    raise AssertionError("Unexpected fixtures request")
                raise AssertionError("Dedicated endpoint used despite embedded batch")

            def _store_detail_batch(self, *, requested_ids, data):
                for row in data["response"]:
                    if "events" in row:
                        self._store_raw(
                            match, RawMatchData.DataType.EVENT,
                            {"response": row["events"]},
                        )
                return len(requested_ids)

            def _store_raw(self, match, kind, packet):
                GlobalApiFootballCollector._store_raw(match, kind, packet)

        instance = Collector()
        # Route deterministic event slot, no additional provider call.
        selected = now
        for delta in range(6):
            option = now + timedelta(minutes=3 * delta)
            if int(option.timestamp() // 180) % 6 == 0:
                selected = option
                break
        with patch(
            "data_collector.api_football.live_all_service.GlobalApiFootballCollector",
            return_value=instance,
        ):
            run_live_all(
                links=[link], now=selected,
                options={
                    "max_requests": 2,
                    "max_fixtures": 20,
                    "request_interval": 0.25,
                    "daily_reserve": 1200,
                },
                final_statuses={"finished", "cancelled"},
                log=lambda message: None,
            )
        self.assertEqual(instance.client.request_count, 2)
        self.assertTrue(RawMatchData.objects.filter(
            match=match, data_type="event", provider="api_football",
        ).exists())
        snapshots = list(ProviderRawSnapshot.objects.order_by("pk"))
        self.assertEqual(len(snapshots), 4)
        self.assertEqual(snapshots[0].endpoint, "fixtures")
        self.assertTrue(snapshots[0].metadata["batch_embedded"])
        self.assertEqual(snapshots[1].endpoint, "fixtures")
        self.assertEqual(snapshots[1].metadata["source_mode"], "live_detail_batch")
        self.assertEqual(snapshots[1].external_match_id, link.external_id)
