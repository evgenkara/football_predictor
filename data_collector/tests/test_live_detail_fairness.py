"""Tests for fair and quota-bounded LIVE detail coverage."""
from contextlib import contextmanager
from datetime import datetime, timezone

from django.test import SimpleTestCase, TestCase

from data_collector.api_football.live_all_service import (
    _detail_budget_allows,
    _live_detail_batch,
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
