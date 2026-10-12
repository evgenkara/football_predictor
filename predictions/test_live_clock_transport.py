"""LIVE minute delivery across full Product Sync and additive LIVE Delta."""
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from football.models import Match, RawMatchData, Season, Team, Tournament
from predictions.services.product_sync import (
    MODEL_ORDER, _canonical_dependency_sections, _empty_section,
    build_live_delta_payload, build_product_payload, import_product_payload,
)
from web.services.match_center import build_match_live_state


class LiveClockTransportTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        tournament = Tournament.objects.create(name="Clock Transport League")
        season = Season.objects.create(tournament=tournament, name="2026")
        home = Team.objects.create(name="Clock Home")
        away = Team.objects.create(name="Clock Away")
        self.match = Match.objects.create(
            tournament=tournament,
            season=season,
            home_team=home,
            away_team=away,
            start_timestamp=self.now - timedelta(minutes=52),
            status="live",
            home_score=1,
            away_score=0,
            raw_data={"api_football": {
                "fixture": {"status": {"short": "2H", "elapsed": 52}}
            }},
        )

    def payload(self):
        sections = {
            label: _empty_section(label, model)
            for label, model in MODEL_ORDER
        }
        sections.update(
            _canonical_dependency_sections(
                Match.objects.filter(pk=self.match.pk)
            )
        )
        return {"sections": sections}

    def test_full_and_live_delta_include_clock_not_full_match_raw(self):
        full = build_product_payload(now=self.now)
        delta = build_live_delta_payload(
            since=self.now - timedelta(minutes=5), now=self.now
        )
        for packet in (full, delta):
            clock = packet["sections"]["web.LiveClock"]
            self.assertEqual(
                clock["fields"], ["match_id", "updated_at", "elapsed", "short"]
            )
            self.assertEqual(len(clock["rows"]), 1)
            self.assertEqual(clock["rows"][0]["elapsed"], 52)
            self.assertNotIn(
                "raw_data", packet["sections"]["football.Match"]["fields"]
            )

    def test_import_and_render_without_provider_fixture_row(self):
        packet = self.payload()
        Match.objects.filter(pk=self.match.pk).update(raw_data={})
        first = import_product_payload(packet)
        self.assertEqual(first["web.LiveClock"]["updated"], 1)
        self.match.refresh_from_db()
        state = build_match_live_state(self.match)
        self.assertEqual(state["elapsed"], 52)
        self.assertEqual(state["event_count"], 0)
        self.assertEqual(state["status_text"], "LIVE · 52′")
        again = import_product_payload(packet)
        self.assertEqual(again["web.LiveClock"]["updated"], 0)

    def test_newer_actual_fixture_minute_has_precedence(self):
        RawMatchData.objects.create(
            match=self.match,
            provider="api_football",
            data_type="fixture",
            data={"response": [{"fixture": {
                "status": {"short": "2H", "elapsed": 57}
            }}]},
        )
        state = build_match_live_state(self.match)
        self.assertEqual(state["elapsed"], 57)


    def test_newer_clock_overrides_stale_provider_fixture(self):
        raw = RawMatchData.objects.create(
            match=self.match,
            provider="api_football",
            data_type="fixture",
            data={"response": [{"fixture": {
                "status": {"short": "2H", "elapsed": 48}
            }}]},
        )
        RawMatchData.objects.filter(pk=raw.pk).update(
            fetched_at=self.now - timedelta(minutes=5)
        )
        self.match.refresh_from_db()
        state = build_match_live_state(self.match)
        self.assertEqual(state["elapsed"], 52)
        self.assertEqual(state["status_text"], "LIVE · 52′")

    def test_compact_clock_never_rewinds_provider_fixture(self):
        raw = RawMatchData.objects.create(
            match=self.match,
            provider="api_football",
            data_type="fixture",
            data={"response": [{"fixture": {
                "status": {"short": "2H", "elapsed": 57}
            }}]},
        )
        RawMatchData.objects.filter(pk=raw.pk).update(
            fetched_at=self.now - timedelta(minutes=5)
        )
        self.match.refresh_from_db()
        self.assertEqual(build_match_live_state(self.match)["elapsed"], 57)

    def test_terminal_match_never_receives_stale_clock(self):
        packet = self.payload()
        Match.objects.filter(pk=self.match.pk).update(
            raw_data={},
            updated_at=self.now + timedelta(minutes=5),
            status="finished",
            home_score=2,
            away_score=0,
        )
        report = import_product_payload(packet)
        self.assertEqual(report["web.LiveClock"]["updated"], 0)
        self.match.refresh_from_db()
        self.assertEqual(self.match.status, "finished")
        self.assertEqual(self.match.raw_data, {})
        self.assertFalse(build_match_live_state(self.match)["is_live"])

    def test_invalid_packet_rolls_back(self):
        packet = self.payload()
        packet["sections"]["web.LiveClock"]["rows"][0]["elapsed"] = 999
        Match.objects.filter(pk=self.match.pk).update(raw_data={})
        with self.assertRaises(RuntimeError):
            import_product_payload(packet)
        self.match.refresh_from_db()
        self.assertEqual(self.match.raw_data, {})

    def test_legacy_payload_without_clock_remains_supported(self):
        packet = self.payload()
        packet["sections"].pop("web.LiveClock")
        result = import_product_payload(packet)
        self.assertEqual(result["web.LiveClock"]["updated"], 0)
