"""One complete native-ID test: provider RAW -> Product Sync -> Match Center."""
from datetime import timedelta

from django.test import SimpleTestCase, TestCase
from unittest.mock import patch
from django.utils import timezone

from football.models import ExternalTeamId, Match, RawMatchData, Season, Team, Tournament
from predictions.services.product_sync import (
    _import_api_player_nationalities, _public_api_player_nationality_rows,
)
from provider_data.models import Provider, ProviderRawSnapshot
from web.services.team_center import _build_team_squad


class VerifiedMatchdayNationalityTransportTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        league = Tournament.objects.create(name="Transport League")
        season = Season.objects.create(tournament=league, name="2026")
        self.home = Team.objects.create(name="Fixture Home")
        self.away = Team.objects.create(name="Fixture Away")
        self.match = Match.objects.create(
            tournament=league, season=season, home_team=self.home,
            away_team=self.away, start_timestamp=self.now-timedelta(days=1),
            status="finished",
        )
        ExternalTeamId.objects.create(
            team=self.home, provider="api_football", external_id="109",
        )
        ExternalTeamId.objects.create(
            team=self.away, provider="api_football", external_id="888",
        )
        self.api_lineup = {"response": [{
            "team": {"id": 109, "name": self.home.name},
            "startXI": [{"player": {"id": 276, "name": "Neymar",
                                      "number": 10, "pos": "F"}}],
            "substitutes": [{"player": {"id": 277, "name": "Reserve",
                                          "number": 11, "pos": "F"}}],
        }, {
            "team": {"id": 888, "name": self.away.name},
            "startXI": [{"player": {"id": 901, "name": "Opposition",
                                      "number": 1, "pos": "G"}}],
        }]}
        RawMatchData.objects.create(
            match=self.match, provider="api_football",
            data_type="lineups", data=self.api_lineup,
        )

    def test_profile_without_roster_propagates_to_team_and_matchday_squad(self):
        provider = Provider.objects.create(
            slug="api_football", name="API-Football",
        )
        ProviderRawSnapshot.objects.create(
            provider=provider, endpoint="/players/profiles",
            semantic_status="success", capability="player_identity",
            fetched_at=self.now, external_player_id="276",
            payload={"response": [{
                "player": {"id": 276, "name": "Neymar",
                           "nationality": "Brazil"},
            }]},
        )
        section = {
            "fields": ["team_id", "external_team_id", "players"],
            "rows": _public_api_player_nationality_rows(
                Match.objects.filter(pk=self.match.pk),
            ),
        }
        self.assertEqual(len(section["rows"]), 1)
        self.assertEqual(section["rows"][0]["team_id"], self.home.pk)
        self.assertEqual(section["rows"][0]["players"], [
            {"id": 276, "nationality": "br"},
        ])
        self.assertEqual(_import_api_player_nationalities(section)["updated"], 1)
        self.assertEqual(_import_api_player_nationalities(section)["updated"], 0)
        self.home.refresh_from_db()
        self.assertEqual(
            self.home.raw_data["api_football_player_nationalities"]["players"],
            {"276": "br"},
        )
        displayed = _build_team_squad(self.home, self.match)
        self.assertEqual(
            next(p for p in displayed if str(p["id"]) == "276")["nationality_flag"],
            "🇧🇷",
        )
        self.assertEqual(
            next(p for p in displayed if str(p["id"]) == "277")["nationality_flag"],
            "",
        )

    def test_saved_squad_raw_can_restore_club_without_http(self):
        from data_collector.management.commands.collect_api_football_team_squads import replay_saved_squads
        provider = Provider.objects.create(
            slug="api_football", name="API-Football",
        )
        squad_players = [
            {"id": 5000 + n, "name": f"Player {n}", "number": n + 1,
             "position": "Defender", "photo": ""}
            for n in range(11)
        ]
        ProviderRawSnapshot.objects.create(
            provider=provider, endpoint="/players/squads",
            external_team_id="109", semantic_status="success",
            capability="player_identity", fetched_at=self.now,
            payload={"response": [{
                "team": {"id": 109}, "players": squad_players,
            }]},
        )
        with patch(
            "data_collector.management.commands.collect_api_football_team_squads.ApiFootballClient",
            side_effect=AssertionError("Raw replay must not call HTTP"),
        ):
            result = replay_saved_squads()
        self.assertEqual(result["http"], 0)
        self.assertEqual(result["teams_recovered"], 1)
        self.assertEqual(result["players_recovered"], 11)
        self.home.refresh_from_db()
        self.assertEqual(len(
            self.home.raw_data["api_football_current_squad"]["players"]
        ), 11)

    def test_matchday_candidates_exist_without_registered_squads(self):
        from data_collector.management.commands.collect_api_football_player_nationalities import _candidates
        candidates = _candidates(self.now)
        home = next(row for row in candidates if row[1] == self.home.pk)
        self.assertEqual(home[2], "109")
        self.assertIn("276", home[3])
        self.assertIn("277", home[3])
        away = next(row for row in candidates if row[1] == self.away.pk)
        self.assertIn("901", away[3])

    def test_provider_mismatch_not_assigned(self):
        provider = Provider.objects.create(
            slug="api_football", name="API-Football",
        )
        ProviderRawSnapshot.objects.create(
            provider=provider, endpoint="/players",
            external_team_id="109", capability="historical_player_stats",
            semantic_status="success", fetched_at=self.now,
            payload={"response": [{
                "player": {"id": 276, "nationality": "France"},
                "statistics": [{"team": {"id": 999}}],
            }]},
        )
        rows = _public_api_player_nationality_rows(
            Match.objects.filter(pk=self.match.pk),
        )
        self.assertEqual(rows, [])

    def test_verified_previous_team_profile_follows_unique_player_id(self):
        provider = Provider.objects.create(
            slug="api_football", name="API-Football",
        )
        ProviderRawSnapshot.objects.create(
            provider=provider, endpoint="/players",
            semantic_status="success", capability="historical_player_stats",
            fetched_at=self.now, external_team_id="999",
            payload={"response": [{
                "player": {"id": 276, "nationality": "Brazil"},
                "statistics": [{"team": {"id": 999}}],
            }]},
        )
        result = _public_api_player_nationality_rows(
            Match.objects.filter(pk=self.match.pk),
        )
        self.assertEqual(result[0]["players"], [{
            "id": 276, "nationality": "br",
        }])

    def test_cannot_import_player_code_to_unverified_club(self):
        from django.core.exceptions import ObjectDoesNotExist
        section = {
            "fields": ["team_id", "external_team_id", "players"],
            "rows": [{
                "team_id": self.home.pk, "external_team_id": "888",
                "players": [{"id": 276, "nationality": "br"}],
            }],
        }
        with self.assertRaises(RuntimeError):
            _import_api_player_nationalities(section)

    def test_existing_country_never_cleared_by_empty_incremental_sync(self):
        self.home.raw_data = {"api_football_player_nationalities": {
            "team_api_id": "109", "players": {"276": "br"},
        }}
        self.home.save(update_fields=["raw_data"])
        section = {
            "fields": ["team_id", "external_team_id", "players"],
            "rows": [{
                "team_id": self.home.pk, "external_team_id": "109",
                "players": [{"id": 277, "nationality": "fr"}],
            }],
        }
        self.assertEqual(_import_api_player_nationalities(section)["updated"], 1)
        self.home.refresh_from_db()
        self.assertEqual(
            self.home.raw_data["api_football_player_nationalities"]["players"],
            {"276": "br", "277": "fr"},
        )


class SquadBatchQuotaGuardTests(SimpleTestCase):
    def test_multiple_successful_squads_and_stop_on_quota_pause(self):
        from data_collector.management.commands.collect_api_football_team_squads import collect_many
        with patch(
            "data_collector.management.commands.collect_api_football_team_squads.replay_saved_squads",
            return_value={"teams_recovered": 0, "players_recovered": 0, "http": 0},
        ), patch(
            "data_collector.management.commands.collect_api_football_team_squads.collect_once",
            side_effect=[
                {"status": "SAVED", "http": 1, "players": 26},
                {"status": "SAVED", "http": 1, "players": 29},
                {"status": "QUOTA_PAUSED", "http": 0},
            ],
        ) as once:
            result = collect_many(apply=True, max_requests=12)
        self.assertEqual(once.call_count, 3)
        self.assertEqual(result["teams_saved"], 2)
        self.assertEqual(result["players_saved"], 55)
        self.assertEqual(result["requests"], 2)
        self.assertEqual(result["status"], "QUOTA_PAUSED")

    def test_batch_preview_is_zero_http_and_invalid_cap_rejected(self):
        from data_collector.management.commands.collect_api_football_team_squads import collect_many
        with patch(
            "data_collector.management.commands.collect_api_football_team_squads.collect_once",
            return_value={"status": "DUE", "team_id": 1, "http": 0},
        ) as once:
            self.assertEqual(
                collect_many(apply=False, max_requests=12)["status"], "DUE",
            )
        self.assertEqual(once.call_count, 1)
        with self.assertRaises(ValueError):
            collect_many(apply=True, max_requests=21)
