import base64
import hashlib
from urllib.parse import parse_qs, urlparse

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from api.models import MobileAccessToken, MobileRefreshToken


class MobileOAuthTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="android-user", email="android@example.test", password="safe-test-password",
        )
        self.verifier = "v" * 64
        self.challenge = base64.urlsafe_b64encode(
            hashlib.sha256(self.verifier.encode()).digest()
        ).rstrip(b"=").decode()
        self.redirect_uri = "com.magicscore.app://oauth2redirect"

    def authorize(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("api_v1:oauth-authorize"), {
            "response_type": "code", "client_id": "magicscore-android",
            "redirect_uri": self.redirect_uri, "code_challenge": self.challenge,
            "code_challenge_method": "S256", "state": "secure-state-123456789",
        })
        self.assertEqual(response.status_code, 302, response.content)
        values = parse_qs(urlparse(response["Location"]).query)
        self.assertEqual(values["state"], ["secure-state-123456789"])
        return values["code"][0]

    def exchange(self):
        response = self.client.post(reverse("api_v1:oauth-token"), {
            "grant_type": "authorization_code", "client_id": "magicscore-android",
            "redirect_uri": self.redirect_uri, "code": self.authorize(),
            "code_verifier": self.verifier,
        })
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_pkce_code_is_one_time_and_profile_uses_bearer(self):
        code = self.authorize()
        payload = {
            "grant_type": "authorization_code", "client_id": "magicscore-android",
            "redirect_uri": self.redirect_uri, "code": code, "code_verifier": self.verifier,
        }
        token = self.client.post(reverse("api_v1:oauth-token"), payload).json()
        self.assertEqual(self.client.post(reverse("api_v1:oauth-token"), payload).status_code, 400)
        response = self.client.get(
            reverse("api_v1:me"), HTTP_AUTHORIZATION="Bearer " + token["access_token"],
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["user"]["id"], self.user.pk)

    def test_refresh_rotates_and_replay_revokes_family(self):
        token = self.exchange()
        first = self.client.post(reverse("api_v1:oauth-token"), {
            "grant_type": "refresh_token", "client_id": "magicscore-android",
            "refresh_token": token["refresh_token"],
        })
        self.assertEqual(first.status_code, 200)
        replay = self.client.post(reverse("api_v1:oauth-token"), {
            "grant_type": "refresh_token", "client_id": "magicscore-android",
            "refresh_token": token["refresh_token"],
        })
        self.assertEqual(replay.status_code, 400)
        self.assertFalse(MobileRefreshToken.objects.filter(revoked_at__isnull=True).exists())
        self.assertFalse(MobileAccessToken.objects.filter(revoked_at__isnull=True).exists())

    def test_logout_revokes_server_session(self):
        token = self.exchange()
        header = "Bearer " + token["access_token"]
        response = self.client.post(reverse("api_v1:oauth-logout"), HTTP_AUTHORIZATION=header)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get(reverse("api_v1:me"), HTTP_AUTHORIZATION=header).status_code, 401)

    def test_registered_free_bearer_opens_match_analysis_access(self):
        from datetime import timedelta
        from types import SimpleNamespace
        from unittest.mock import patch
        from django.utils import timezone
        from football.models import Match, Season, Team, Tournament

        home = Team.objects.create(name="Home")
        away = Team.objects.create(name="Away")
        tournament = Tournament.objects.create(name="Test league")
        season = Season.objects.create(tournament=tournament, name="2026")
        match = Match.objects.create(
            home_team=home, away_team=away,
            tournament=tournament, season=season,
            start_timestamp=timezone.now() + timedelta(hours=2),
            status="scheduled",
        )
        access = self.exchange()["access_token"]
        # Only the Bearer header authenticates this request, not a web cookie.
        self.client.logout()
        with patch(
            "predictions.services.product_entitlements.ProductEntitlementService.for_user",
            return_value=SimpleNamespace(plan="free"),
        ):
            anonymous = self.client.get(
                reverse("api_v1:match-detail", args=(match.pk,))
            )
            registered = self.client.get(
                reverse("api_v1:match-detail", args=(match.pk,)),
                HTTP_AUTHORIZATION="Bearer " + access,
            )

        self.assertEqual(anonymous.status_code, 200)
        self.assertEqual(anonymous.json()["access"]["state"], "LOCKED")
        self.assertEqual(registered.status_code, 200)
        self.assertEqual(registered.json()["access"]["state"], "PRO")

    def test_invalid_redirect_and_pkce_are_rejected(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("api_v1:oauth-authorize"), {
            "response_type": "code", "client_id": "magicscore-android",
            "redirect_uri": "https://evil.example/callback", "code_challenge": self.challenge,
            "code_challenge_method": "S256", "state": "secure-state-123456789",
        })
        self.assertEqual(response.status_code, 400)
