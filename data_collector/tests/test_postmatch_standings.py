"""Post-FT standings refresh never sends real HTTP in tests."""
from datetime import timedelta
from unittest.mock import Mock, patch

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from football.models import (
    ExternalSeasonId, ExternalTournamentId, Match, Season, Team,
    Tournament, TournamentStandings,
)


class PostmatchStandingsTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.tournament = Tournament.objects.create(name="Live League")
        self.season = Season.objects.create(
            tournament=self.tournament, name="2026",
        )
        self.home = Team.objects.create(name="Home")
        self.away = Team.objects.create(name="Away")
        self.match = Match.objects.create(
            tournament=self.tournament, season=self.season,
            home_team=self.home, away_team=self.away,
            start_timestamp=self.now - timedelta(hours=2),
            status="finished", home_score=2, away_score=0,
        )
        ExternalTournamentId.objects.create(
            tournament=self.tournament, provider="api_football",
            external_id="140",
        )
        ExternalSeasonId.objects.create(
            season=self.season, provider="api_football",
            external_id="140:2026",
        )
        self.valid = {
            "response": [{"league": {"id": 140, "season": 2026,
                "standings": [[
                    {"rank": 1, "team": {"id": 11, "name": "Home"},
                     "points": 17, "all": {"played": 7}},
                    {"rank": 2, "team": {"id": 12, "name": "Away"},
                     "points": 10, "all": {"played": 7}},
                ]]}}],
        }
        self.table = TournamentStandings.objects.create(
            tournament=self.tournament, season=self.season,
            provider="api_football", league_external_id="140",
            season_external_id="2026", data={"response": []},
            fetched_at=self.now - timedelta(minutes=30),
        )

    def run_collector(self, response):
        collector = Mock()
        collector.quota_available.return_value = True
        collector._request.return_value = response
        collector.client.request_count = 1
        collector.client.daily_remaining = 70000
        with patch(
            "data_collector.management.commands.sync_magicscore_standings.GlobalApiFootballCollector",
            return_value=collector,
        ), patch(
            "data_collector.api_football.client.requests.sessions.Session.get",
            side_effect=AssertionError("No provider HTTP"),
        ):
            call_command(
                "sync_magicscore_standings",
                commit=True, past_days=1, future_days=0,
                max_tables=3, max_age_minutes=360,
                max_requests=3, postmatch_hours=4,
                postmatch_retry_minutes=15,
            )
        return collector

    def test_finished_match_bypasses_six_hour_ttl_and_saved_data(self):
        collector = self.run_collector(self.valid)
        self.assertEqual(collector._request.call_count, 1)
        self.table.refresh_from_db()
        self.assertEqual(
            self.table.data["response"][0]["league"]["standings"][0][0]["points"], 17
        )
        # A just-refreshed table does not trigger another provider request.
        collector = self.run_collector(self.valid)
        self.assertEqual(collector._request.call_count, 0)

    def test_empty_or_malformed_response_does_not_erase_last_table(self):
        self.table.data = self.valid
        self.table.save(update_fields=["data"])
        prior = self.table.fetched_at
        collector = self.run_collector({"response": []})
        self.assertEqual(collector._request.call_count, 1)
        self.table.refresh_from_db()
        self.assertEqual(self.table.data, self.valid)
        self.assertEqual(self.table.fetched_at, prior)

    def test_scheduled_match_obeys_normal_six_hour_ttl(self):
        self.match.status = "scheduled"
        self.match.save(update_fields=["status", "updated_at"])
        collector = self.run_collector(self.valid)
        self.assertEqual(collector._request.call_count, 0)
