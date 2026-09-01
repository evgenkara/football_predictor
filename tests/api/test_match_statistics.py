from datetime import datetime, timezone

from django.test import TestCase
from django.urls import reverse

from football.application.statistics import get_match_statistics
from football.models import (
    ExternalProvider,
    Match,
    MatchStatistics,
    RawMatchData,
    Season,
    Team,
    Tournament,
)


class MatchStatisticsApiTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.home = Team.objects.create(name="Synthetic Home")
        cls.away = Team.objects.create(name="Synthetic Away")
        cls.tournament = Tournament.objects.create(name="Synthetic League")
        cls.season = Season.objects.create(
            tournament=cls.tournament,
            name="2026/27",
        )
        cls.match = cls.create_match()
        cls.empty_match = cls.create_match()

    @classmethod
    def create_match(cls):
        return Match.objects.create(
            home_team=cls.home,
            away_team=cls.away,
            tournament=cls.tournament,
            season=cls.season,
            start_timestamp=datetime(2026, 9, 1, 18, 0, tzinfo=timezone.utc),
            status="finished",
        )

    @classmethod
    def create_statistics(cls, match, provider, **values):
        raw = RawMatchData.objects.create(
            match=match,
            provider=provider,
            data_type=RawMatchData.DataType.STATISTICS,
            data={"synthetic": True, "provider_fixture_id": "private"},
            normalization_status=RawMatchData.NormalizationStatus.SUCCESS,
        )
        return MatchStatistics.objects.create(
            match=match,
            provider=provider,
            raw_source=raw,
            **values,
        )

    def statistics_url(self, match=None):
        return reverse("api:v1:match-statistics", args=[(match or self.match).id])

    def test_complete_public_contract_and_nulls(self):
        self.create_statistics(
            self.match,
            ExternalProvider.API_FOOTBALL,
            home_xg=1.72,
            away_xg=None,
            home_shots=15,
            away_shots=8,
            home_shots_on_goal=6,
            away_shots_on_goal=3,
            home_shots_off_goal=5,
            away_shots_off_goal=3,
            home_blocked_shots=4,
            away_blocked_shots=2,
            home_shots_inside_box=10,
            away_shots_inside_box=5,
            home_shots_outside_box=5,
            away_shots_outside_box=3,
            home_possession=57.0,
            away_possession=43.0,
            home_corners=7,
            away_corners=3,
            home_offsides=2,
            away_offsides=1,
            home_fouls=11,
            away_fouls=14,
            home_yellow_cards=2,
            away_yellow_cards=3,
            home_red_cards=0,
            away_red_cards=1,
            home_goalkeeper_saves=3,
            away_goalkeeper_saves=5,
            home_goals_prevented=0.4,
            away_goals_prevented=-0.2,
            home_passes=520,
            away_passes=390,
            home_passes_accurate=448,
            away_passes_accurate=315,
            home_passes_pct=86.2,
            away_passes_pct=80.8,
        )

        response = self.client.get(self.statistics_url())

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "match_id": self.match.id,
                "available": True,
                "statistics": {
                    "expected_goals": {"home": 1.72, "away": None},
                    "shots": {
                        "total": {"home": 15, "away": 8},
                        "on_target": {"home": 6, "away": 3},
                        "off_target": {"home": 5, "away": 3},
                        "blocked": {"home": 4, "away": 2},
                        "inside_box": {"home": 10, "away": 5},
                        "outside_box": {"home": 5, "away": 3},
                    },
                    "possession": {"home": 57.0, "away": 43.0},
                    "corners": {"home": 7, "away": 3},
                    "offsides": {"home": 2, "away": 1},
                    "fouls": {"home": 11, "away": 14},
                    "cards": {
                        "yellow": {"home": 2, "away": 3},
                        "red": {"home": 0, "away": 1},
                    },
                    "goalkeeping": {
                        "saves": {"home": 3, "away": 5},
                        "goals_prevented": {"home": 0.4, "away": -0.2},
                    },
                    "passing": {
                        "total": {"home": 520, "away": 390},
                        "accurate": {"home": 448, "away": 315},
                        "accuracy_percent": {"home": 86.2, "away": 80.8},
                    },
                },
            },
        )

    def test_unknown_match_and_known_match_without_statistics(self):
        self.assertEqual(
            self.client.get("/api/v1/matches/999999999/statistics/").status_code,
            404,
        )
        response = self.client.get(self.statistics_url(self.empty_match))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {"match_id": self.empty_match.id, "available": False, "statistics": None},
        )

    def test_sofascore_is_supported_fallback(self):
        row = self.create_statistics(
            self.match,
            ExternalProvider.SOFASCORE,
            home_xg=2.25,
        )
        selected_match, selected = get_match_statistics(self.match.id)
        self.assertEqual(selected_match.id, self.match.id)
        self.assertEqual(selected.id, row.id)
        self.assertEqual(
            self.client.get(self.statistics_url()).json()["statistics"]["expected_goals"]["home"],
            2.25,
        )

    def test_api_football_wins_and_fields_are_never_merged(self):
        self.create_statistics(
            self.match,
            ExternalProvider.SOFASCORE,
            home_xg=9.9,
            home_shots=20,
        )
        primary = self.create_statistics(
            self.match,
            ExternalProvider.API_FOOTBALL,
            home_xg=1.5,
            home_shots=None,
        )

        _, selected = get_match_statistics(self.match.id)
        payload = self.client.get(self.statistics_url()).json()

        self.assertEqual(selected.id, primary.id)
        self.assertEqual(payload["statistics"]["expected_goals"]["home"], 1.5)
        self.assertIsNone(payload["statistics"]["shots"]["total"]["home"])

    def test_private_source_and_metadata_are_absent(self):
        self.create_statistics(self.match, ExternalProvider.API_FOOTBALL, home_xg=1.0)
        payload = self.client.get(self.statistics_url()).json()
        serialized = str(payload).lower()
        for private_name in (
            "provider",
            "raw_source",
            "provider_fixture_id",
            "synthetic",
            "normalization_status",
            "normalization_attempts",
            "normalization_error",
            "fetched_at",
            "normalized_at",
            "created_at",
            "updated_at",
        ):
            self.assertNotIn(private_name, serialized)

    def test_endpoint_is_get_only_and_existing_routes_regress(self):
        url = self.statistics_url()
        for method in (self.client.post, self.client.put, self.client.patch, self.client.delete):
            self.assertEqual(method(url, {}).status_code, 405)

        self.assertEqual(self.client.get("/api/v1/").status_code, 200)
        self.assertEqual(self.client.get("/api/v1/health/").status_code, 200)
        self.assertEqual(self.client.get("/api/v1/teams/").status_code, 200)
        self.assertEqual(self.client.get("/api/v1/tournaments/").status_code, 200)
        self.assertEqual(self.client.get("/api/v1/seasons/").status_code, 200)
        self.assertEqual(self.client.get("/api/v1/matches/").status_code, 200)
        self.assertEqual(self.client.get(f"/api/v1/matches/{self.match.id}/").status_code, 200)
