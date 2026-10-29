from datetime import datetime, timedelta, timezone as dt_timezone
from io import StringIO
import json
import os
from zoneinfo import ZoneInfo
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase

from data_collector.api_football.prematch_t48 import (
    PrematchT48Collector,
    temporal_slot,
)
from data_collector.api_football.quota import QuotaPaused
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
    ApiFootballPredictionSnapshot,
    ApiFootballPrematchCollectionState,
    CanonicalOddsQuote,
    MagicscorePredictionSnapshot,
    OfficialPick,
)
from predictions.services.product_sync import (
    PREMATCH_INJURY_SECTION,
    PREMATCH_PREDICTION_SECTION,
    build_product_payload,
)
from predictions.services.odds_foundation.canonical_ledger import materialize_api_football


def coverage(**values):
    return {
        "response": [{
            "league": {"id": 39},
            "seasons": [{"year": 2026, "coverage": values}],
        }],
    }


def prediction(value="55%"):
    return {"response": [{"predictions": {
        "percent": {"home": value, "draw": "25%", "away": "20%"},
        "winner": {"id": 1, "name": "Home", "comment": "source"},
        "goals": {"home": "1-2", "away": "0-1"},
        "win_or_draw": True,
    }}]}


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.request_count = 0
        self.closed = False

    def get(self, endpoint, params, use_cache=False):
        self.request_count += 1
        if not self.responses:
            raise AssertionError(f"unexpected call {endpoint} {params}")
        value = self.responses.pop(0)
        if isinstance(value, Exception):
            raise value
        return value

    def close(self):
        self.closed = True


class TemporalSlotTests(SimpleTestCase):
    def test_boundaries_are_utc_safe_across_kyiv_midnight_and_dst(self):
        kyiv = ZoneInfo("Europe/Kyiv")
        before_dst = datetime(2026, 3, 28, 23, 30, tzinfo=kyiv)
        kickoff = datetime(2026, 3, 30, 0, 0, tzinfo=kyiv)
        hours = (kickoff.astimezone(dt_timezone.utc) - before_dst.astimezone(dt_timezone.utc)).total_seconds() / 3600
        self.assertEqual(hours, 23.5)
        self.assertEqual(temporal_slot(hours), "T24")
        self.assertEqual(temporal_slot(48), "T48")
        self.assertEqual(temporal_slot(24), "T24")
        self.assertEqual(temporal_slot(6), "T6")
        self.assertIsNone(temporal_slot(0))


class PrematchT48Tests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.tournament = Tournament.objects.create(name="Premier League")
        cls.season = Season.objects.create(tournament=cls.tournament, name="2026")
        cls.home = Team.objects.create(name="Home")
        cls.away = Team.objects.create(name="Away")
        ExternalSeasonId.objects.create(
            season=cls.season,
            provider=ExternalProvider.API_FOOTBALL,
            external_id="39:2026",
        )

    def setUp(self):
        self.now = datetime(2026, 10, 29, 0, 30, tzinfo=dt_timezone.utc)
        self.next_fixture = 2000

    def make_match(self, hours=47, status="scheduled"):
        self.next_fixture += 1
        match = Match.objects.create(
            home_team=self.home,
            away_team=self.away,
            tournament=self.tournament,
            season=self.season,
            start_timestamp=self.now + timedelta(hours=hours),
            status=status,
        )
        link = ExternalMatchId.objects.create(
            match=match,
            provider=ExternalProvider.API_FOOTBALL,
            external_id=str(self.next_fixture),
        )
        return match, link

    def collect(self, client, *, now=None, kind="predictions", max_requests=20):
        current = now or self.now
        return PrematchT48Collector(
            kind=kind,
            client=client,
            now=current,
            clock=lambda: current,
            max_requests=max_requests,
        ).run()

    def test_t48_capture_is_idempotent_and_does_not_touch_pro(self):
        match, _ = self.make_match()
        first = FakeClient([coverage(predictions=True), prediction()])
        result = self.collect(first)
        snapshot = ApiFootballPredictionSnapshot.objects.get(match=match)
        self.assertEqual(snapshot.snapshot_label, "T48")
        self.assertEqual(snapshot.captured_at, self.now)
        self.assertEqual(result["useful"], 1)

        second = FakeClient([])
        again = self.collect(second)
        self.assertEqual(again["fresh"], 1)
        self.assertEqual(second.request_count, 0)
        self.assertEqual(ApiFootballPredictionSnapshot.objects.count(), 1)
        self.assertEqual(MagicscorePredictionSnapshot.objects.count(), 0)
        self.assertEqual(OfficialPick.objects.count(), 0)

    def test_t24_and_t6_are_distinct_historic_snapshots(self):
        match, _ = self.make_match(hours=47)
        self.collect(FakeClient([coverage(predictions=True), prediction("51%")]))
        at_t24 = match.start_timestamp - timedelta(hours=23)
        self.collect(FakeClient([coverage(predictions=True), prediction("52%")] ), now=at_t24)
        at_t6 = match.start_timestamp - timedelta(hours=5)
        self.collect(FakeClient([coverage(predictions=True), prediction("53%")] ), now=at_t6)
        rows = ApiFootballPredictionSnapshot.objects.filter(match=match).order_by("captured_at")
        self.assertEqual(list(rows.values_list("snapshot_label", flat=True)), ["T48", "T24", "T6"])
        self.assertEqual(list(rows.values_list("home_probability", flat=True)), [0.51, 0.52, 0.53])

    def test_empty_retry_is_bounded_and_append_only(self):
        match, _ = self.make_match()
        empty_raw = {"results": 0, "response": []}
        self.collect(FakeClient([coverage(predictions=True), empty_raw]))
        first = ApiFootballPredictionSnapshot.objects.get(match=match)
        first_id = first.pk
        before_ttl = FakeClient([])
        deferred = self.collect(before_ttl, now=self.now + timedelta(hours=5, minutes=59))
        self.assertEqual(deferred["retry_deferred"], 1)
        self.assertEqual(before_ttl.request_count, 0)

        retried_at = self.now + timedelta(hours=6)
        promoted = self.collect(
            FakeClient([coverage(predictions=True), prediction()]), now=retried_at,
        )
        self.assertEqual(promoted["useful"], 1)
        self.assertEqual(ApiFootballPredictionSnapshot.objects.count(), 2)
        first.refresh_from_db()
        self.assertEqual(first.pk, first_id)
        self.assertFalse(first.available)
        state = ApiFootballPrematchCollectionState.objects.get(match=match)
        self.assertEqual(state.attempts, 2)
        self.assertEqual(state.status, state.Status.CAPTURED)

    def test_reschedule_creates_new_slot_state_without_overwrite(self):
        match, _ = self.make_match()
        self.collect(FakeClient([coverage(predictions=True), prediction("51%")]))
        old_kickoff = match.start_timestamp
        match.start_timestamp += timedelta(hours=12)
        match.save(update_fields=("start_timestamp",))
        later = self.now + timedelta(hours=12)
        self.collect(FakeClient([coverage(predictions=True), prediction("52%")] ), now=later)
        self.assertEqual(ApiFootballPredictionSnapshot.objects.filter(match=match).count(), 2)
        self.assertEqual(
            set(ApiFootballPredictionSnapshot.objects.filter(match=match).values_list("kickoff", flat=True)),
            {old_kickoff, match.start_timestamp},
        )
        self.assertEqual(ApiFootballPrematchCollectionState.objects.filter(match=match).count(), 2)

    def test_quota_stop_is_reported_without_snapshot(self):
        self.make_match()
        result = self.collect(FakeClient([QuotaPaused("consumer_daily_budget", 100)]))
        self.assertEqual(result["quota_hold"], "consumer_daily_budget")
        self.assertFalse(ApiFootballPredictionSnapshot.objects.exists())

    def test_one_provider_error_does_not_starve_next_fixture(self):
        first, _ = self.make_match(hours=46)
        second, _ = self.make_match(hours=47)
        client = FakeClient([
            coverage(predictions=True), RuntimeError("provider fault"), prediction(),
        ])
        result = self.collect(client)
        self.assertEqual(result["failed"], 1)
        self.assertEqual(result["useful"], 1)
        self.assertFalse(ApiFootballPredictionSnapshot.objects.filter(match=first).exists())
        self.assertTrue(ApiFootballPredictionSnapshot.objects.filter(match=second, available=True).exists())

    def test_provider_unavailable_is_distinct_and_terminal_for_slot(self):
        match, _ = self.make_match()
        result = self.collect(FakeClient([coverage(predictions=False)]))
        self.assertEqual(result["unavailable"], 1)
        state = ApiFootballPrematchCollectionState.objects.get(match=match)
        self.assertEqual(state.status, state.Status.UNAVAILABLE)
        again = FakeClient([])
        self.collect(again)
        self.assertEqual(again.request_count, 0)

    def test_status_and_ambiguous_identity_block_http(self):
        self.make_match(status="postponed")
        match, _ = self.make_match()
        ExternalMatchId.objects.create(
            match=match,
            provider=ExternalProvider.API_FOOTBALL,
            external_id="ambiguous",
        )
        client = FakeClient([])
        result = self.collect(client)
        self.assertEqual(result["identity_blocked"], 1)
        self.assertEqual(client.request_count, 0)

    def test_injury_snapshot_and_product_transport_are_typed_and_bounded(self):
        match, _ = self.make_match()
        raw = {"response": [{"player": {"id": 9}, "reason": "test"}]}
        result = self.collect(
            FakeClient([coverage(injuries=True), raw]), kind="injuries",
        )
        self.assertEqual(result["useful"], 1)
        snapshot = ApiFootballInjurySnapshot.objects.get(match=match)
        self.assertEqual(snapshot.injury_count, 1)
        with patch.dict(
            os.environ,
            {"MAGICSCORE_PREMATCH_PRODUCT_V7_ENABLED": "1"},
        ):
            payload = build_product_payload(now=self.now)
        injury_section = payload["sections"][PREMATCH_INJURY_SECTION]
        prediction_section = payload["sections"][PREMATCH_PREDICTION_SECTION]
        self.assertEqual(len(injury_section["rows"]), 1)
        self.assertNotIn("raw_data", injury_section["fields"])
        self.assertNotIn("raw_data", prediction_section["fields"])
        self.assertLessEqual(len(injury_section["rows"]), 3)

    def test_odds_pages_keep_exact_market_identity_and_reach_public_sync(self):
        match, link = self.make_match()
        first = {
            "paging": {"current": 1, "total": 2},
            "response": [{"update": "2026-10-28T20:00:00Z", "bookmakers": [{
                "id": 7, "name": "Book", "bets": [{
                    "id": 1, "name": "Match Winner", "values": [
                        {"value": "Home", "odd": "2.10"},
                        {"value": "Draw", "odd": "3.20"},
                    ],
                }],
            }]}],
        }
        second = {
            "paging": {"current": 2, "total": 2},
            "response": [{"update": "2026-10-28T21:00:00Z", "bookmakers": [{
                "id": 7, "name": "Book", "bets": [{
                    "id": 8, "name": "Both Teams Score", "values": [
                        {"value": "Yes", "odd": "1.90"},
                    ],
                }],
            }]}],
        }
        result = self.collect(
            FakeClient([coverage(odds=True), first, second]), kind="odds",
        )
        self.assertEqual(result["api_calls"], 3)
        snapshot = ApiFootballOddsSnapshot.objects.get(match=match)
        self.assertEqual(snapshot.fixture_id, link.external_id)
        self.assertEqual(len(snapshot.raw_data["pages"]), 2)
        self.assertEqual(snapshot.bookmaker_count, 1)
        self.assertEqual(snapshot.bet_count, 2)

        materialized = materialize_api_football(after_pk=0)
        self.assertEqual(materialized["quotes_attempted"], 3)
        self.assertEqual(CanonicalOddsQuote.objects.filter(match=match).count(), 3)
        payload = build_product_payload(now=self.now)
        public = payload["sections"]["predictions.CanonicalOddsQuote"]
        self.assertEqual(len(public["rows"]), 3)
        self.assertTrue(all(row["source_snapshot_key"] == f"api_football:{snapshot.pk}" for row in public["rows"]))

    def test_misaligned_second_odds_page_is_blocked_before_materialization(self):
        match, link = self.make_match()
        expected_date = match.start_timestamp.isoformat()
        first = {
            "paging": {"current": 1, "total": 2},
            "response": [{"fixture": {"id": int(link.external_id), "date": expected_date}, "bookmakers": []}],
        }
        malicious = {
            "paging": {"current": 2, "total": 2},
            "response": [{"fixture": {"id": 999999, "date": expected_date}, "bookmakers": []}],
        }
        result = self.collect(
            FakeClient([coverage(odds=True), first, malicious]), kind="odds",
        )
        self.assertEqual(result["identity_blocked"], 1)
        self.assertFalse(ApiFootballOddsSnapshot.objects.filter(match=match).exists())
        self.assertFalse(CanonicalOddsQuote.objects.filter(match=match).exists())
        state = ApiFootballPrematchCollectionState.objects.get(match=match, kind="odds")
        self.assertEqual(state.status, state.Status.BLOCKED)
        self.assertIn("fixture_id_mismatch", state.last_error)

    def test_provider_old_kickoff_after_reschedule_is_blocked_for_prediction(self):
        match, link = self.make_match()
        old_kickoff = match.start_timestamp - timedelta(hours=4)
        raw = prediction()
        raw["response"][0]["fixture"] = {
            "id": int(link.external_id),
            "date": old_kickoff.isoformat(),
        }
        result = self.collect(FakeClient([coverage(predictions=True), raw]))
        self.assertEqual(result["identity_blocked"], 1)
        self.assertFalse(ApiFootballPredictionSnapshot.objects.filter(match=match).exists())
        state = ApiFootballPrematchCollectionState.objects.get(match=match)
        self.assertEqual(state.status, state.Status.BLOCKED)
        self.assertIn("fixture_kickoff_mismatch", state.last_error)

    def test_legacy_multi_t24_collision_fails_explicitly_without_mutation(self):
        from data_collector.api_football.prospective import save_odds_observation

        match, link = self.make_match(hours=23)
        for offset in (2, 1):
            ApiFootballOddsSnapshot.objects.create(
                match=match,
                fixture_id=link.external_id,
                snapshot_label="T24",
                kickoff=match.start_timestamp,
                captured_at=self.now - timedelta(hours=offset),
                hours_to_kickoff=23 + offset,
                available=False,
            )
        before = list(ApiFootballOddsSnapshot.objects.filter(match=match).values())
        observation = {
            "fixture_id": link.external_id,
            "kickoff": match.start_timestamp,
            "captured_at": self.now,
            "hours_to_kickoff": 23,
            "available": True,
            "source_updated_at": None,
            "bookmaker_count": 1,
            "bet_count": 1,
            "raw_data": {"response": []},
        }
        with self.assertRaisesRegex(ValueError, "multiple legacy T24 snapshots"):
            save_odds_observation(link, observation)
        self.assertEqual(before, list(ApiFootballOddsSnapshot.objects.filter(match=match).values()))

    def test_coverage_error_in_one_kind_does_not_stop_command(self):
        match, _ = self.make_match()
        clients = [
            FakeClient([{"response": "malformed"}]),
            FakeClient([coverage(injuries=True), {"response": []}]),
            FakeClient([coverage(odds=True), {
                "paging": {"current": 1, "total": 1}, "response": [],
            }]),
        ]
        output = StringIO()
        with patch(
            "data_collector.management.commands.collect_api_football_prematch_t48.ApiFootballClient",
            side_effect=clients,
        ):
            call_command(
                "collect_api_football_prematch_t48",
                max_requests_per_kind=10,
                stdout=output,
            )
        report = json.loads(output.getvalue())
        by_kind = {row["kind"]: row for row in report["kinds"]}
        self.assertIsNotNone(by_kind["predictions"]["coverage_error"])
        self.assertEqual(by_kind["predictions"]["failed"], 1)
        self.assertEqual(by_kind["injuries"]["captured"], 1)
        self.assertEqual(by_kind["odds"]["captured"], 1)
        self.assertTrue(ApiFootballInjurySnapshot.objects.filter(match=match).exists())
        self.assertTrue(ApiFootballOddsSnapshot.objects.filter(match=match).exists())
        self.assertTrue(all(client.closed for client in clients))

    def test_explicit_kinds_exclude_odds_and_reject_duplicates(self):
        match, _ = self.make_match()
        clients = [
            FakeClient([coverage(predictions=True), prediction()]),
            FakeClient([
                coverage(injuries=True),
                {"response": [{"player": {"id": 9}, "reason": "test"}]},
            ]),
        ]
        output = StringIO()
        with patch(
            "data_collector.management.commands.collect_api_football_prematch_t48.ApiFootballClient",
            side_effect=clients,
        ) as client_class:
            call_command(
                "collect_api_football_prematch_t48",
                kinds=["predictions", "injuries"],
                max_requests_per_kind=10,
                stdout=output,
            )
        self.assertEqual(client_class.call_count, 2)
        self.assertTrue(ApiFootballPredictionSnapshot.objects.filter(match=match).exists())
        self.assertTrue(ApiFootballInjurySnapshot.objects.filter(match=match).exists())
        self.assertFalse(ApiFootballOddsSnapshot.objects.filter(match=match).exists())
        self.assertEqual(
            [row["kind"] for row in json.loads(output.getvalue())["kinds"]],
            ["predictions", "injuries"],
        )
        with self.assertRaisesRegex(CommandError, "must not contain duplicates"):
            call_command(
                "collect_api_football_prematch_t48",
                kinds=["predictions", "predictions"],
                max_requests_per_kind=10,
            )
