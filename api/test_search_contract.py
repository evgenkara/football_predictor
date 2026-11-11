"""Search must return useful results even when archive-player lookup times out."""
from unittest.mock import patch

from django.db import DatabaseError
from django.test import TestCase
from django.urls import reverse

from football.models import Team, Tournament


class PublicSearchContractTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.team = Team.objects.create(name="Liverpool FC", country_code="ENG")
        cls.tournament = Tournament.objects.create(
            name="Premier League", country_code="ENG",
        )

    def test_website_and_android_share_team_search(self):
        with patch("web.search_views._query_player_candidates", return_value=[]):
            web = self.client.get(reverse("web:search-api"), {"q": "Liverpool"})
            mobile = self.client.get(reverse("api_v1:search"), {"q": "Liverpool"})
        self.assertEqual(web.status_code, 200)
        self.assertEqual(mobile.status_code, 200)
        self.assertEqual(web.json()["teams"][0]["id"], self.team.pk)
        results = mobile.json()["results"]
        self.assertEqual(mobile.json()["schema_version"], 1)
        self.assertTrue(any(
            item["type"] == "team" and item["id"] == self.team.pk
            for item in results
        ))

    def test_player_lookup_failure_does_not_break_team_search(self):
        with patch(
            "web.search_views._query_player_candidates",
            side_effect=DatabaseError("statement timeout"),
        ):
            web = self.client.get(reverse("web:search-api"), {"q": "Liverpool"})
            mobile = self.client.get(reverse("api_v1:search"), {"q": "Liverpool"})
        self.assertEqual(web.status_code, 200)
        self.assertEqual(mobile.status_code, 200)
        self.assertEqual(web.json()["players"], [])
        self.assertEqual(web.json()["teams"][0]["id"], self.team.pk)
        self.assertTrue(any(item["type"] == "team"
                            for item in mobile.json()["results"]))

    def test_android_search_has_competitions_and_short_query_guard(self):
        with patch("web.search_views._query_player_candidates", return_value=[]):
            mobile = self.client.get(reverse("api_v1:search"), {"q": "Premier"})
        self.assertEqual(mobile.status_code, 200)
        self.assertTrue(any(
            row["type"] == "competition" and row["id"] == self.tournament.pk
            for row in mobile.json()["results"]
        ))
        short = self.client.get(reverse("api_v1:search"), {"q": "a"})
        self.assertEqual(short.json()["results"], [])
