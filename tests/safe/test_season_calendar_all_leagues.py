"""All-league season calendar release gate: mocked source data and test DB only."""
import json
import os
from datetime import datetime, timedelta, timezone as dt_timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from data_collector.api_football.archive_policy import BUDGETS
from data_collector.api_football.quota import DailyQuota, QuotaPaused
from data_collector.management.commands.sync_api_football_season_calendar import (
    due_pairs, future_fixtures, select_active_seasons,
)
from football.models import (
    ExternalSeasonId, ExternalTournamentId, Match, Season, Team, Tournament,
)
from predictions.services.product_sync import (
    build_product_payload, select_seasonal_match_batch,
)


NOW = datetime(2026, 11, 9, 7, 30, tzinfo=dt_timezone.utc)


class SeasonAPIContracts(SimpleTestCase):
    def test_multi_league_future_rows_without_whitelist(self):
        row = {
            "fixture": {"id": 701, "date": "2027-01-08T20:00:00+00:00",
                        "status": {"short": "NS"}},
            "league": {"id": 999, "season": 2026},
        }
        selected = future_fixtures(
            {"errors": [], "paging": {"total": 1}, "response": [row]},
            league=999, season=2026, now=NOW,
        )
        self.assertEqual(len(selected), 1)

    def test_source_identity_mismatch_blocks_entire_batch(self):
        row = {
            "fixture": {"id": 701, "date": "2027-01-08T20:00:00+00:00",
                        "status": {"short": "NS"}},
            "league": {"id": 1000, "season": 2026},
        }
        with self.assertRaises(CommandError):
            future_fixtures({"response": [row]}, league=999, season=2026, now=NOW)

    def test_provisional_tbd_and_finished_are_never_projected(self):
        rows = [
            {"fixture": {"id": n, "date": "2027-01-08T20:00:00+00:00",
                         "status": {"short": short}},
             "league": {"id": 999, "season": 2026}}
            for n, short in ((101, "TBD"), (102, "FT"), (103, "NS"))
        ]
        selected = future_fixtures({"response": rows}, league=999, season=2026, now=NOW)
        self.assertEqual([r["fixture"]["id"] for r in selected], [103])

    def test_undated_tbd_does_not_abort_valid_future_fixtures(self):
        rows = [
            {"fixture": {"id": 301, "date": None,
                         "status": {"short": "TBD"}},
             "league": {"id": 999, "season": 2026}},
            {"fixture": {"id": 302, "date": "2027-01-08T20:00:00+00:00",
                         "status": {"short": "NS"}},
             "league": {"id": 999, "season": 2026}},
        ]
        selected = future_fixtures({"response": rows}, league=999, season=2026, now=NOW)
        self.assertEqual([r["fixture"]["id"] for r in selected], [302])

    def test_weekly_refresh_and_no_fuzzy_identity(self):
        state = {"version": 1, "last_success": {
            "39:2026": (NOW - timedelta(days=1)).isoformat(),
            "140:2026": (NOW - timedelta(days=8)).isoformat(),
        }}
        due = due_pairs([(39, 2026), (140, 2026), (999, 2026)], state, NOW, 7)
        self.assertEqual(due, [(999, 2026), (140, 2026)])

    def test_paid_season_lane_is_hard_capped_and_preserves_live(self):
        with TemporaryDirectory() as folder, patch.dict(
            os.environ, {"API_FOOTBALL_DAILY_LIMIT": "75000"}
        ):
            ledger = Path(folder) / "quota.json"
            before = {"day": timezone.now().date().isoformat(),
                      "remaining": 25285,
                      "confirmed_api_limit": 75000,
                      "quota_status_baselined_day": timezone.now().date().isoformat(),
                      "used": {"player_career": 10000, "match_center": 1047, "odds": 287}}
            ledger.write_text(json.dumps(before))
            caps = {**BUDGETS, "match_center": 6500, "calendar": 1000}
            quota = DailyQuota(ledger, "calendar", caps)
            quota.charge(500)
            charged = json.loads(ledger.read_text())
            self.assertEqual(charged["used"]["calendar"], 1)
            self.assertEqual(charged["used"]["match_center"], 1047)
            charged["used"]["calendar"] = 1000
            ledger.write_text(json.dumps(charged))
            with self.assertRaises(QuotaPaused) as exc:
                quota.charge(500)
            self.assertEqual(exc.exception.reason, "consumer_daily_budget")

    def test_product_sync_cursor_changes_only_after_ack_code_path(self):
        source = (Path(__file__).resolve().parents[2] /
                  "scripts/magicscore_full_product_from_delivery.sh").read_text()
        self.assertIn('magicscore_verify_remote_ack "$IMPORT_LOG"', source)
        self.assertIn('SEASONAL_CALENDAR: VPS_ACK_OK', source)
        self.assertIn('--seasonal-max-rows 2000', source)
        self.assertIn("SEASONAL_CALENDAR_EXPORT", source)


class CanonicalSeasonCoverageTests(TestCase):
    def setUp(self):
        self.home = Team.objects.create(name="Club A")
        self.away = Team.objects.create(name="Club B")
        self.seasons = []
        for league in (39, 140, 999):
            tour = Tournament.objects.create(name=f"League {league}")
            season = Season.objects.create(name="2026", tournament=tour)
            ExternalTournamentId.objects.create(
                tournament=tour, provider="api_football",
                external_id=str(league if league != 999 else 777),
            )
            ExternalSeasonId.objects.create(
                season=season, provider="api_football",
                external_id=f"{league}:2026",
            )
            Match.objects.create(
                home_team=self.home, away_team=self.away,
                tournament=tour, season=season,
                start_timestamp=NOW + timedelta(days=4), status="scheduled",
            )
            self.seasons.append((tour, season))

    def test_all_exact_active_leagues_and_no_guessed_id(self):
        self.assertEqual(select_active_seasons(NOW), [(39, 2026), (140, 2026)])

    def test_distant_pages_rotate_and_skip_provisional_games(self):
        tour1, season1 = self.seasons[0]
        tour2, season2 = self.seasons[1]
        match1 = Match.objects.create(
            home_team=self.home, away_team=self.away,
            tournament=tour1, season=season1,
            start_timestamp=NOW + timedelta(days=40), status="scheduled",
        )
        match2 = Match.objects.create(
            home_team=self.home, away_team=self.away,
            tournament=tour2, season=season2,
            start_timestamp=NOW + timedelta(days=110), status="scheduled",
        )
        Match.objects.create(
            home_team=self.home, away_team=self.away,
            tournament=tour1, season=season1,
            start_timestamp=NOW + timedelta(days=90), status="tbd",
        )
        first, cursor, more = select_seasonal_match_batch(
            now=NOW, after_id=0, limit=1, horizon_days=400,
        )
        self.assertEqual(first, [match1.pk])
        self.assertTrue(more)
        second, end, more2 = select_seasonal_match_batch(
            now=NOW, after_id=cursor, limit=1, horizon_days=400,
        )
        self.assertEqual(second, [match2.pk])
        self.assertEqual(end, 0)
        self.assertFalse(more2)

    def test_distant_fixture_is_in_existing_v5_payload_without_long_range_raw(self):
        tour, season = self.seasons[0]
        far = Match.objects.create(
            home_team=self.home, away_team=self.away,
            tournament=tour, season=season,
            start_timestamp=NOW + timedelta(days=80), status="scheduled",
        )
        normal = build_product_payload(
            past_days=3, future_days=14, now=NOW,
        )
        extended = build_product_payload(
            past_days=3, future_days=14, now=NOW,
            seasonal_match_ids=(far.pk,),
        )
        self.assertEqual(extended["schema_version"], normal["schema_version"])
        before = {row["id"] for row in normal["sections"]["football.Match"]["rows"]}
        after = {row["id"] for row in extended["sections"]["football.Match"]["rows"]}
        self.assertNotIn(far.pk, before)
        self.assertIn(far.pk, after)
        self.assertEqual(
            len(extended["sections"]["football.RawMatchData"]["rows"]),
            len(normal["sections"]["football.RawMatchData"]["rows"]),
        )
