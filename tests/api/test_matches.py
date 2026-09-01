import sys
from datetime import datetime, timezone

from django.test import TestCase
from django.urls import resolve, reverse

from football.models import Match, Season, Team, Tournament


class MatchApiTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.alpha = Team.objects.create(
            name="Synthetic Alpha FC", short_name="Alpha", sofascore_id=800001
        )
        cls.beta = Team.objects.create(
            name="Synthetic Beta United", short_name="Beta", sofascore_id=800002
        )
        cls.gamma = Team.objects.create(
            name="Synthetic Gamma City", short_name="Gamma", sofascore_id=800003
        )
        cls.league = Tournament.objects.create(
            name="Synthetic Test League", country_code="GB", sofascore_id=810001
        )
        cls.cup = Tournament.objects.create(
            name="Synthetic Test Cup", country_code="FR", sofascore_id=810002
        )
        cls.season = Season.objects.create(
            tournament=cls.league, name="2026/27", sofascore_id=820001
        )
        cls.cup_season = Season.objects.create(
            tournament=cls.cup, name="2026", sofascore_id=820002
        )

        cls.midnight = cls.create_match(
            cls.alpha,
            cls.beta,
            cls.league,
            cls.season,
            datetime(2026, 9, 1, 0, 0, tzinfo=timezone.utc),
            "notstarted",
        )
        cls.same_time = cls.create_match(
            cls.gamma,
            cls.alpha,
            cls.cup,
            cls.cup_season,
            datetime(2026, 9, 1, 0, 0, tzinfo=timezone.utc),
            "inprogress",
            1,
            0,
        )
        cls.finished = cls.create_match(
            cls.beta,
            cls.gamma,
            cls.league,
            cls.season,
            datetime(2026, 9, 1, 18, 30, tzinfo=timezone.utc),
            "FT",
            2,
            1,
        )
        cls.postponed = cls.create_match(
            cls.alpha,
            cls.gamma,
            cls.league,
            cls.season,
            datetime(2026, 9, 1, 21, 0, tzinfo=timezone.utc),
            "postponed",
        )
        cls.next_day = cls.create_match(
            cls.beta,
            cls.alpha,
            cls.cup,
            cls.cup_season,
            datetime(2026, 9, 2, 0, 0, tzinfo=timezone.utc),
            "mystery-provider-state",
        )

    @classmethod
    def create_match(
        cls, home, away, tournament, season, kickoff, status, home_score=None, away_score=None
    ):
        return Match.objects.create(
            home_team=home,
            away_team=away,
            tournament=tournament,
            season=season,
            start_timestamp=kickoff,
            status=status,
            home_score=home_score,
            away_score=away_score,
            sofascore_id=830000 + Match.objects.count(),
            raw_data={"provider_fixture_id": "hidden"},
        )

    def test_list_is_paginated_ordered_and_has_public_contract(self):
        response = self.client.get("/api/v1/matches/")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(set(payload), {"count", "next", "previous", "results"})
        self.assertEqual(payload["count"], 5)
        self.assertEqual(
            [item["id"] for item in payload["results"]],
            [
                self.midnight.id,
                self.same_time.id,
                self.finished.id,
                self.postponed.id,
                self.next_day.id,
            ],
        )
        item = payload["results"][0]
        self.assertEqual(
            item,
            {
                "id": self.midnight.id,
                "kickoff_at": "2026-09-01T00:00:00Z",
                "status": "scheduled",
                "home_team": {
                    "id": self.alpha.id,
                    "name": "Synthetic Alpha FC",
                    "short_name": "Alpha",
                },
                "away_team": {
                    "id": self.beta.id,
                    "name": "Synthetic Beta United",
                    "short_name": "Beta",
                },
                "tournament": {
                    "id": self.league.id,
                    "name": "Synthetic Test League",
                    "country_code": "GB",
                },
                "season": {"id": self.season.id, "name": "2026/27"},
                "score": {"home": None, "away": None},
            },
        )
        self.assertTrue(item["kickoff_at"].endswith("Z"))
        self.assertEqual(
            next(row for row in payload["results"] if row["id"] == self.finished.id)[
                "score"
            ],
            {"home": 2, "away": 1},
        )
        forbidden = {
            "sofascore_id",
            "raw_data",
            "provider_fixture_id",
            "external_match_id",
            "created_at",
            "updated_at",
        }
        self.assertTrue(forbidden.isdisjoint(item))
        self.assertNotIn("FT", {row["status"] for row in payload["results"]})

    def test_detail_not_found_and_read_only_methods(self):
        response = self.client.get(f"/api/v1/matches/{self.finished.id}/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["id"], self.finished.id)
        self.assertEqual(response.json()["status"], "finished")
        self.assertEqual(self.client.get("/api/v1/matches/999999999/").status_code, 404)
        self.assertEqual(self.client.post("/api/v1/matches/", {}).status_code, 405)
        for method in (self.client.put, self.client.patch, self.client.delete):
            self.assertEqual(method(f"/api/v1/matches/{self.finished.id}/").status_code, 405)

    def test_utc_date_filter_has_inclusive_and_exclusive_boundaries(self):
        response = self.client.get("/api/v1/matches/?date=2026-09-01")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [item["id"] for item in response.json()["results"]],
            [self.midnight.id, self.same_time.id, self.finished.id, self.postponed.id],
        )
        for invalid in ("hello", "2026-99-99"):
            self.assertEqual(self.client.get(f"/api/v1/matches/?date={invalid}").status_code, 400)

    def test_canonical_tournament_and_team_filters(self):
        tournament = self.client.get(f"/api/v1/matches/?tournament={self.cup.id}")
        self.assertEqual(
            [item["id"] for item in tournament.json()["results"]],
            [self.same_time.id, self.next_day.id],
        )
        team = self.client.get(f"/api/v1/matches/?team={self.alpha.id}")
        self.assertEqual(
            [item["id"] for item in team.json()["results"]],
            [self.midnight.id, self.same_time.id, self.postponed.id, self.next_day.id],
        )
        self.assertEqual(self.client.get("/api/v1/matches/?tournament=provider").status_code, 400)
        self.assertEqual(self.client.get("/api/v1/matches/?team=provider").status_code, 400)

    def test_public_status_serialization_filters_and_validation(self):
        expected = {
            "scheduled": [self.midnight.id],
            "live": [self.same_time.id],
            "finished": [self.finished.id],
            "postponed": [self.postponed.id],
            "unknown": [self.next_day.id],
        }
        for status, ids in expected.items():
            response = self.client.get(f"/api/v1/matches/?status={status}")
            self.assertEqual(response.status_code, 200)
            self.assertEqual([item["id"] for item in response.json()["results"]], ids)
            self.assertTrue(all(item["status"] == status for item in response.json()["results"]))

        self.assertEqual(self.client.get("/api/v1/matches/?status=flying").status_code, 400)

    def test_filters_compose(self):
        cases = (
            (f"date=2026-09-01&tournament={self.league.id}", [self.midnight.id, self.finished.id, self.postponed.id]),
            (f"date=2026-09-01&team={self.gamma.id}", [self.same_time.id, self.finished.id, self.postponed.id]),
            ("date=2026-09-01&status=finished", [self.finished.id]),
            (f"team={self.beta.id}&status=finished", [self.finished.id]),
        )
        for query, expected_ids in cases:
            response = self.client.get(f"/api/v1/matches/?{query}")
            self.assertEqual(response.status_code, 200)
            self.assertEqual([item["id"] for item in response.json()["results"]], expected_ids)

    def test_pagination_is_bounded(self):
        self.assertEqual(len(self.client.get("/api/v1/matches/?page_size=2").json()["results"]), 2)
        for index in range(101):
            self.create_match(
                self.alpha,
                self.beta,
                self.league,
                self.season,
                datetime(2027, 1, 1, 0, index % 60, tzinfo=timezone.utc),
                "scheduled",
            )
        self.assertEqual(len(self.client.get("/api/v1/matches/?page_size=1000").json()["results"]), 100)

    def test_routes_regressions_and_provider_boundary(self):
        self.assertEqual(reverse("api:v1:match-list"), "/api/v1/matches/")
        self.assertEqual(
            reverse("api:v1:match-detail", args=[self.finished.id]),
            f"/api/v1/matches/{self.finished.id}/",
        )
        self.assertEqual(self.client.get("/api/v1/").status_code, 200)
        self.assertEqual(self.client.get("/api/v1/health/").status_code, 200)
        self.assertEqual(self.client.get("/api/v1/teams/").status_code, 200)
        self.assertEqual(self.client.get("/api/v1/tournaments/").status_code, 200)
        self.assertEqual(self.client.get("/api/v1/seasons/").status_code, 200)
        self.assertEqual(resolve("/admin/").url_name, "index")

        provider_prefixes = (
            "data_collector.api_football",
            "data_collector.sofascore",
            "data_collector.oddspapi",
        )
        self.assertEqual(
            [name for name in sys.modules if name.startswith(provider_prefixes)], []
        )
