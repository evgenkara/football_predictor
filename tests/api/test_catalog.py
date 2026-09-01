import sys

from django.test import TestCase
from django.urls import resolve, reverse

from football.models import Season, Team, Tournament


class CatalogApiTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.beta = Team.objects.create(
            name="Beta United",
            slug="beta-united",
            short_name="Beta",
            country_code="TST",
            gender="male",
            sofascore_id=900002,
            raw_data={"provider": "hidden"},
        )
        cls.alpha = Team.objects.create(
            name="Alpha FC",
            slug="alpha-fc",
            short_name="Alpha",
            country_code="TST",
            gender="female",
            sofascore_id=900001,
            raw_data={"provider": "hidden"},
        )
        cls.cup = Tournament.objects.create(
            name="Test Cup",
            slug="test-cup",
            country_code="TST",
            sofascore_id=910002,
            raw_data={"provider": "hidden"},
        )
        cls.league = Tournament.objects.create(
            name="Test League",
            slug="test-league",
            country_code="TST",
            sofascore_id=910001,
            raw_data={"provider": "hidden"},
        )
        cls.later_season = Season.objects.create(
            tournament=cls.league,
            name="Season 2027/28",
            sofascore_id=920002,
            raw_data={"provider": "hidden"},
        )
        cls.season = Season.objects.create(
            tournament=cls.league,
            name="Season 2026/27",
            sofascore_id=920001,
            raw_data={"provider": "hidden"},
        )
        cls.cup_season = Season.objects.create(
            tournament=cls.cup,
            name="Season 2026/27",
            sofascore_id=920003,
            raw_data={"provider": "hidden"},
        )

    def assert_private_fields_hidden(self, payload):
        self.assertNotIn("raw_data", payload)
        self.assertNotIn("sofascore_id", payload)
        self.assertNotIn("created_at", payload)
        self.assertNotIn("updated_at", payload)

    def test_team_list_is_paginated_ordered_and_public(self):
        response = self.client.get("/api/v1/teams/")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(set(payload), {"count", "next", "previous", "results"})
        self.assertEqual(payload["count"], 2)
        self.assertEqual(
            [team["name"] for team in payload["results"]],
            ["Alpha FC", "Beta United"],
        )
        self.assertEqual(
            payload["results"][0],
            {
                "id": self.alpha.id,
                "name": "Alpha FC",
                "slug": "alpha-fc",
                "short_name": "Alpha",
                "country_code": "TST",
                "gender": "female",
            },
        )
        self.assert_private_fields_hidden(payload["results"][0])

    def test_team_detail_and_not_found(self):
        response = self.client.get(f"/api/v1/teams/{self.beta.id}/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["id"], self.beta.id)
        self.assert_private_fields_hidden(response.json())
        self.assertEqual(self.client.get("/api/v1/teams/999999999/").status_code, 404)

    def test_tournament_list_and_detail_are_public(self):
        response = self.client.get("/api/v1/tournaments/")

        self.assertEqual(response.status_code, 200)
        results = response.json()["results"]
        self.assertEqual([item["name"] for item in results], ["Test Cup", "Test League"])
        self.assertEqual(
            results[0],
            {
                "id": self.cup.id,
                "name": "Test Cup",
                "slug": "test-cup",
                "country_code": "TST",
            },
        )
        self.assert_private_fields_hidden(results[0])

        detail = self.client.get(f"/api/v1/tournaments/{self.league.id}/")
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json()["id"], self.league.id)
        self.assertEqual(
            self.client.get("/api/v1/tournaments/999999999/").status_code,
            404,
        )

    def test_season_list_and_detail_include_tournament_summary(self):
        response = self.client.get("/api/v1/seasons/")

        self.assertEqual(response.status_code, 200)
        results = response.json()["results"]
        self.assertEqual(
            [(item["tournament"]["name"], item["name"]) for item in results],
            [
                ("Test Cup", "Season 2026/27"),
                ("Test League", "Season 2026/27"),
                ("Test League", "Season 2027/28"),
            ],
        )
        season_payload = results[1]
        self.assertEqual(season_payload["tournament_id"], self.league.id)
        self.assertEqual(
            season_payload["tournament"],
            {"id": self.league.id, "name": "Test League"},
        )
        self.assert_private_fields_hidden(season_payload)

        detail = self.client.get(f"/api/v1/seasons/{self.season.id}/")
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json()["id"], self.season.id)
        self.assertEqual(self.client.get("/api/v1/seasons/999999999/").status_code, 404)

    def test_page_size_is_supported_and_capped_at_100(self):
        Team.objects.bulk_create(
            [Team(name=f"Synthetic Team {index:03d}") for index in range(105)]
        )

        small_page = self.client.get("/api/v1/teams/?page_size=1&page=2").json()
        capped_page = self.client.get("/api/v1/teams/?page_size=1000").json()

        self.assertEqual(len(small_page["results"]), 1)
        self.assertIsNotNone(small_page["next"])
        self.assertIsNotNone(small_page["previous"])
        self.assertEqual(len(capped_page["results"]), 100)
        self.assertEqual(capped_page["count"], 107)

    def test_catalog_routes_are_get_only(self):
        for path in ("/api/v1/teams/", "/api/v1/tournaments/", "/api/v1/seasons/"):
            self.assertEqual(self.client.post(path, {}).status_code, 405)

    def test_catalog_does_not_import_provider_clients(self):
        self.client.get("/api/v1/teams/")
        self.client.get("/api/v1/tournaments/")
        self.client.get("/api/v1/seasons/")
        provider_module_prefixes = (
            "data_collector.api_football",
            "data_collector.sofascore",
            "data_collector.oddspapi",
        )

        imported = [
            name for name in sys.modules if name.startswith(provider_module_prefixes)
        ]
        self.assertEqual(imported, [])

    def test_named_routes_and_admin_resolve(self):
        self.assertEqual(reverse("api:v1:team-list"), "/api/v1/teams/")
        self.assertEqual(
            reverse("api:v1:tournament-detail", args=[self.league.id]),
            f"/api/v1/tournaments/{self.league.id}/",
        )
        self.assertEqual(resolve("/admin/").url_name, "index")
