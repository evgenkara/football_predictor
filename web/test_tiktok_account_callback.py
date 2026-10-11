import time
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from web.models import TikTokAccountCredential
from web.services.tiktok_oauth import (
    TikTokOAuthError,
    digest_oauth_state,
)
from web.tiktok_views import (
    STATE_DIGEST_SESSION_KEY,
    STATE_ISSUED_AT_SESSION_KEY,
)


User = get_user_model()


@override_settings(
    TIKTOK_ENVIRONMENT="sandbox",
    TIKTOK_CLIENT_KEY="test-client-key",
    TIKTOK_CLIENT_SECRET="test-client-secret",
    TIKTOK_ACCOUNT_REDIRECT_URI=(
        "https://magicscore.pro/"
        "tiktok/account/callback/"
    ),
    TIKTOK_ACCOUNT_SCOPES=[
        "video.publish",
    ],
    TIKTOK_OAUTH_STATE_TTL_SECONDS=600,
)
class TikTokAccountOAuthTests(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user(
            username="tiktok-staff",
            password="test-password",
            is_staff=True,
        )

    def _set_pending_state(
        self,
        state="VALID_STATE",
        *,
        age_seconds=0,
    ):
        session = self.client.session

        session[
            STATE_DIGEST_SESSION_KEY
        ] = digest_oauth_state(state)

        session[
            STATE_ISSUED_AT_SESSION_KEY
        ] = (
            int(time.time())
            - age_seconds
        )

        session.save()

    def test_connect_requires_staff(self):
        response = self.client.get(
            reverse(
                "web:tiktok-account-connect"
            )
        )

        self.assertEqual(
            response.status_code,
            302,
        )

        self.assertIn(
            "/account/login/",
            response["Location"],
        )

    def test_connect_builds_tiktok_authorization_url(self):
        self.client.force_login(
            self.staff
        )

        response = self.client.get(
            reverse(
                "web:tiktok-account-connect"
            )
        )

        self.assertEqual(
            response.status_code,
            302,
        )

        parsed = urlparse(
            response["Location"]
        )

        params = parse_qs(
            parsed.query
        )

        self.assertEqual(
            parsed.netloc,
            "www.tiktok.com",
        )

        self.assertEqual(
            params["client_key"],
            ["test-client-key"],
        )

        self.assertEqual(
            params["scope"],
            ["video.publish"],
        )

        self.assertEqual(
            params["response_type"],
            ["code"],
        )

        self.assertNotIn(
            "test-client-secret",
            response["Location"],
        )

        state = params["state"][0]

        session = self.client.session

        self.assertEqual(
            session[
                STATE_DIGEST_SESSION_KEY
            ],
            digest_oauth_state(state),
        )

        self.assertNotEqual(
            session[
                STATE_DIGEST_SESSION_KEY
            ],
            state,
        )

    @patch(
        "web.tiktok_views."
        "exchange_authorization_code"
    )
    def test_callback_persists_encrypted_tokens(
        self,
        exchange,
    ):
        self._set_pending_state()

        exchange.return_value = {
            "access_token":
                "PLAINTEXT_ACCESS_TOKEN",
            "refresh_token":
                "PLAINTEXT_REFRESH_TOKEN",
            "open_id": "OPEN_ID_123",
            "scope": "video.publish",
            "token_type": "Bearer",
            "expires_in": 86400,
            "refresh_expires_in":
                31536000,
        }

        response = self.client.get(
            reverse(
                "web:tiktok-account-callback"
            ),
            {
                "code": "AUTH_CODE",
                "state": "VALID_STATE",
            },
        )

        self.assertEqual(
            response.status_code,
            200,
        )

        credential = (
            TikTokAccountCredential.objects.get(
                integration_key=(
                    "magicscore-primary-sandbox"
                )
            )
        )

        self.assertEqual(
            credential.open_id,
            "OPEN_ID_123",
        )

        self.assertNotIn(
            "PLAINTEXT_ACCESS_TOKEN",
            credential.access_token_ciphertext,
        )

        self.assertNotIn(
            "PLAINTEXT_REFRESH_TOKEN",
            credential.refresh_token_ciphertext,
        )

        self.assertEqual(
            credential.get_access_token(),
            "PLAINTEXT_ACCESS_TOKEN",
        )

        self.assertEqual(
            credential.get_refresh_token(),
            "PLAINTEXT_REFRESH_TOKEN",
        )

        session = self.client.session

        self.assertNotIn(
            STATE_DIGEST_SESSION_KEY,
            session,
        )

    @patch(
        "web.tiktok_views."
        "exchange_authorization_code"
    )
    def test_invalid_state_never_exchanges_code(
        self,
        exchange,
    ):
        self._set_pending_state(
            "EXPECTED_STATE"
        )

        response = self.client.get(
            reverse(
                "web:tiktok-account-callback"
            ),
            {
                "code": "AUTH_CODE",
                "state": "WRONG_STATE",
            },
        )

        self.assertEqual(
            response.status_code,
            400,
        )

        exchange.assert_not_called()

        self.assertFalse(
            TikTokAccountCredential.objects.exists()
        )

    @patch(
        "web.tiktok_views."
        "exchange_authorization_code"
    )
    def test_expired_state_never_exchanges_code(
        self,
        exchange,
    ):
        self._set_pending_state(
            age_seconds=601
        )

        response = self.client.get(
            reverse(
                "web:tiktok-account-callback"
            ),
            {
                "code": "AUTH_CODE",
                "state": "VALID_STATE",
            },
        )

        self.assertEqual(
            response.status_code,
            400,
        )

        exchange.assert_not_called()

    def test_authorization_denial_is_not_reflected(self):
        self._set_pending_state()

        response = self.client.get(
            reverse(
                "web:tiktok-account-callback"
            ),
            {
                "error": "access_denied",
                "error_description":
                    "DO_NOT_REFLECT_THIS",
                "state": "VALID_STATE",
            },
        )

        body = response.content.decode()

        self.assertEqual(
            response.status_code,
            400,
        )

        self.assertNotIn(
            "DO_NOT_REFLECT_THIS",
            body,
        )

        self.assertNotIn(
            "access_denied",
            body,
        )

    @patch(
        "web.tiktok_views."
        "exchange_authorization_code"
    )
    def test_exchange_failure_is_generic(
        self,
        exchange,
    ):
        self._set_pending_state()

        exchange.side_effect = (
            TikTokOAuthError(
                "SENSITIVE_INTERNAL_MESSAGE"
            )
        )

        response = self.client.get(
            reverse(
                "web:tiktok-account-callback"
            ),
            {
                "code": "AUTH_CODE",
                "state": "VALID_STATE",
            },
        )

        body = response.content.decode()

        self.assertEqual(
            response.status_code,
            502,
        )

        self.assertNotIn(
            "SENSITIVE_INTERNAL_MESSAGE",
            body,
        )

        self.assertFalse(
            TikTokAccountCredential.objects.exists()
        )

    @patch(
        "web.tiktok_views."
        "exchange_authorization_code"
    )
    def test_missing_required_scope_is_rejected(
        self,
        exchange,
    ):
        self._set_pending_state()

        exchange.return_value = {
            "access_token": "ACCESS",
            "refresh_token": "REFRESH",
            "open_id": "OPEN",
            "scope": "user.info.basic",
            "token_type": "Bearer",
            "expires_in": 86400,
            "refresh_expires_in":
                31536000,
        }

        response = self.client.get(
            reverse(
                "web:tiktok-account-callback"
            ),
            {
                "code": "AUTH_CODE",
                "state": "VALID_STATE",
            },
        )

        self.assertEqual(
            response.status_code,
            400,
        )

        self.assertFalse(
            TikTokAccountCredential.objects.exists()
        )
