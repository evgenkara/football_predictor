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

    def test_player_name_search_uses_verified_native_profile(self):
        from django.utils import timezone
        from provider_data.models import Provider, ProviderEntityLink
        from provider_data.product_models import ProviderProductEntity

        provider, _ = Provider.objects.get_or_create(
            slug="api_football", defaults={"name": "API-Football"},
        )
        ProviderEntityLink.objects.create(
            provider=provider,
            entity_type="player",
            external_id="777777",
            external_name="Alisson Becker",
        )
        ProviderProductEntity.objects.create(
            identity_hash="a" * 64,
            provider_slug="api_football",
            entity_type="player",
            external_id="777777",
            source_endpoint="/players/profiles",
            source_observation_id=1,
            source_receipt_id=1,
            observed_at=timezone.now(),
            raw_sha256="b" * 64,
            data={"player": {"id": 777777, "name": "Alisson Becker"}},
        )
        web = self.client.get(reverse("web:search-api"), {"q": "Alisson"})
        mobile = self.client.get(reverse("api_v1:search"), {"q": "Alisson"})
        self.assertEqual(web.status_code, 200)
        self.assertEqual(mobile.status_code, 200)
        self.assertEqual(web.json()["players"][0]["id"], 777777)
        self.assertTrue(any(
            item["type"] == "player" and item["id"] == 777777
            for item in mobile.json()["results"]
        ))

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
