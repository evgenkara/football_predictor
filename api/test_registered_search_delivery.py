"""Search and registered FREE analytics contract; no external providers."""
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.db.utils import OperationalError
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from football.models import Team, Tournament
from provider_data.models import Provider, ProviderEntityLink
from predictions.services.pro_analytics_access import access_state, can_view


class MobileBearerForecastCoverageTests(SimpleTestCase):
    def test_public_forecast_endpoints_accept_signed_in_android_bearer(self):
        from api.v1.authentication import MobileBearerAuthentication
        from api.v1.views import (
            home, match_detail, match_analysis, match_list, picks,
        )

        for view in (home, match_detail, match_analysis, match_list, picks):
            with self.subTest(endpoint=view.__name__):
                self.assertIn(
                    MobileBearerAuthentication,
                    view.cls.authentication_classes,
                )


class RegisteredFreeAnalyticsPolicyTests(SimpleTestCase):
    def setUp(self):
        self.match = SimpleNamespace(
            status="scheduled",
            start_timestamp=timezone.now() + timedelta(hours=5),
            home_score=None,
            away_score=None,
        )
        self.registered = SimpleNamespace(is_authenticated=True, is_active=True)
        self.anonymous = SimpleNamespace(is_authenticated=False, is_active=False)

    def test_registered_free_sees_prematch_analysis(self):
        self.assertEqual(
            access_state(self.match, self.registered, effective_plan="free"), "PRO"
        )
        self.assertTrue(can_view(self.match, self.registered, effective_plan="free"))

    def test_guest_remains_locked(self):
        self.assertEqual(
            access_state(self.match, self.anonymous, effective_plan="free"), "LOCKED"
        )

    def test_verified_final_remains_public(self):
        self.match.status = "finished"
        self.match.start_timestamp = timezone.now() - timedelta(hours=4)
        self.match.home_score = 2
        self.match.away_score = 1
        self.assertEqual(
            access_state(self.match, self.anonymous, effective_plan="free"), "PUBLIC"
        )

    def test_unverified_finished_is_not_public(self):
        self.match.status = "finished"
        self.match.start_timestamp = timezone.now() - timedelta(hours=4)
        self.assertEqual(
            access_state(self.match, self.anonymous, effective_plan="free"), "LOCKED"
        )


class UnifiedSearchDeliveryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.team = Team.objects.create(name="Liverpool FC", country_code="ENG")
        Tournament.objects.create(name="Premier League", country_code="ENG")

    def test_web_and_android_find_same_team(self):
        web = self.client.get(reverse("web:search-api"), {"q": "Liverpool"})
        mobile = self.client.get(reverse("api_v1:search"), {"q": "Liverpool"})
        self.assertEqual(web.status_code, 200)
        self.assertEqual(mobile.status_code, 200)
        self.assertEqual(web.json()["teams"][0]["id"], self.team.pk)
        self.assertEqual(mobile.json()["results"][0]["id"], self.team.pk)

    def test_api_returns_competitions(self):
        response = self.client.get(reverse("api_v1:search"), {"q": "Premier"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(any(
            x["type"] == "competition" for x in response.json()["results"]
        ))

    def test_player_archive_timeout_does_not_break_website_or_android(self):
        with patch(
            "web.search_views._query_player_candidates",
            side_effect=OperationalError("statement timeout"),
        ):
            web = self.client.get(reverse("web:search-api"), {"q": "Liverpool"})
            mobile = self.client.get(reverse("api_v1:search"), {"q": "Liverpool"})
        self.assertEqual(web.status_code, 200)
        self.assertEqual(mobile.status_code, 200)
        self.assertEqual(web.json()["teams"][0]["id"], self.team.pk)
        self.assertEqual(mobile.json()["results"][0]["id"], self.team.pk)

    def test_indexed_native_player_name_is_shared_between_clients(self):
        provider = Provider.objects.create(slug="api_football", name="API Football")
        ProviderEntityLink.objects.create(
            provider=provider, entity_type="player",
            external_id="333", external_name="Sample Striker",
        )
        with patch("web.search_views.published_player_ids", return_value={"333"}):
            web = self.client.get(reverse("web:search-api"), {"q": "Striker"})
            mobile = self.client.get(reverse("api_v1:search"), {"q": "Striker"})
        self.assertEqual(web.status_code, 200)
        self.assertEqual(mobile.status_code, 200)
        self.assertEqual(web.json()["players"][0]["id"], 333)
        self.assertTrue(any(
            x["type"] == "player" and x["id"] == 333
            for x in mobile.json()["results"]
        ))

    def test_short_query_is_empty(self):
        response = self.client.get(reverse("api_v1:search"), {"q": "a"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["results"], [])
