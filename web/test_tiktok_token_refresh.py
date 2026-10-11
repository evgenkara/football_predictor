from __future__ import annotations

from datetime import timedelta
from urllib.parse import parse_qs

import httpx
from cryptography.fernet import Fernet

from django.test import (
    SimpleTestCase,
    TestCase,
    override_settings,
)
from django.utils import timezone

from web.models import TikTokAccountCredential
from web.services.tiktok_oauth import (
    TIKTOK_TOKEN_URL,
    refresh_access_token,
)
from web.services.tiktok_posting import (
    TikTokPostingError,
    get_valid_access_token,
)


TEST_FERNET_KEY = (
    Fernet.generate_key().decode("ascii")
)


TEST_SETTINGS = {
    "TIKTOK_ENVIRONMENT": "sandbox",
    "TIKTOK_CLIENT_KEY": "sandbox-client-key",
    "TIKTOK_CLIENT_SECRET": "sandbox-client-secret",
    "TIKTOK_ACCOUNT_SCOPES": [
        "video.publish",
    ],
    "TIKTOK_TOKEN_ENCRYPTION_KEYS": [
        TEST_FERNET_KEY,
    ],
}


@override_settings(**TEST_SETTINGS)
class TikTokRefreshEndpointTests(
    SimpleTestCase
):
    def test_refresh_request_and_response(self):
        def handler(
            request: httpx.Request,
        ) -> httpx.Response:
            self.assertEqual(
                str(request.url),
                TIKTOK_TOKEN_URL,
            )

            form = parse_qs(
                request.content.decode("utf-8")
            )

            self.assertEqual(
                form["client_key"],
                ["sandbox-client-key"],
            )

            self.assertEqual(
                form["client_secret"],
                ["sandbox-client-secret"],
            )

            self.assertEqual(
                form["grant_type"],
                ["refresh_token"],
            )

            self.assertEqual(
                form["refresh_token"],
                ["refresh-old"],
            )

            return httpx.Response(
                200,
                json={
                    "access_token": "access-new",
                    "refresh_token": "refresh-new",
                    "open_id": "open-1",
                    "scope":
                        "user.info.basic,video.publish",
                    "token_type": "Bearer",
                    "expires_in": 86400,
                    "refresh_expires_in": 31536000,
                },
            )

        client = httpx.Client(
            transport=httpx.MockTransport(
                handler
            )
        )

        try:
            result = refresh_access_token(
                refresh_token="refresh-old",
                client_key="sandbox-client-key",
                client_secret="sandbox-client-secret",
                client=client,
            )
        finally:
            client.close()

        self.assertEqual(
            result["access_token"],
            "access-new",
        )

        self.assertEqual(
            result["refresh_token"],
            "refresh-new",
        )


@override_settings(**TEST_SETTINGS)
class TikTokPostingTokenTests(TestCase):
    integration_key = (
        "magicscore-primary-sandbox"
    )

    def make_credential(
        self,
        *,
        access_expires_at=None,
        refresh_expires_at=None,
    ):
        now = timezone.now()

        credential = (
            TikTokAccountCredential(
                integration_key=(
                    self.integration_key
                ),
                open_id="open-old",
                scope=(
                    "user.info.basic,"
                    "video.publish"
                ),
                token_type="Bearer",
                access_token_expires_at=(
                    access_expires_at
                    or now + timedelta(hours=1)
                ),
                refresh_token_expires_at=(
                    refresh_expires_at
                    or now + timedelta(days=300)
                ),
                authorized_at=now,
            )
        )

        credential.set_access_token(
            "access-old"
        )

        credential.set_refresh_token(
            "refresh-old"
        )

        credential.save()

        return credential

    def test_fresh_token_does_not_refresh(self):
        self.make_credential()

        def handler(request):
            raise AssertionError(
                "HTTP request was not expected."
            )

        client = httpx.Client(
            transport=httpx.MockTransport(
                handler
            )
        )

        try:
            token = get_valid_access_token(
                integration_key=(
                    self.integration_key
                ),
                client=client,
            )
        finally:
            client.close()

        self.assertEqual(
            token,
            "access-old",
        )

    def test_force_refresh_rotates_tokens(self):
        credential = self.make_credential()

        def handler(request):
            return httpx.Response(
                200,
                json={
                    "access_token": "access-new",
                    "refresh_token": "refresh-new",
                    "open_id": "open-new",
                    "scope":
                        "user.info.basic,video.publish",
                    "token_type": "Bearer",
                    "expires_in": 86400,
                    "refresh_expires_in": 31536000,
                },
            )

        client = httpx.Client(
            transport=httpx.MockTransport(
                handler
            )
        )

        try:
            token = get_valid_access_token(
                integration_key=(
                    self.integration_key
                ),
                force_refresh=True,
                client=client,
            )
        finally:
            client.close()

        self.assertEqual(
            token,
            "access-new",
        )

        credential.refresh_from_db()

        self.assertEqual(
            credential.get_access_token(),
            "access-new",
        )

        self.assertEqual(
            credential.get_refresh_token(),
            "refresh-new",
        )

        self.assertEqual(
            credential.open_id,
            "open-new",
        )

        self.assertIsNotNone(
            credential.last_refreshed_at
        )

    def test_expired_refresh_token_requires_reauth(
        self,
    ):
        self.make_credential(
            access_expires_at=(
                timezone.now()
                - timedelta(minutes=1)
            ),
            refresh_expires_at=(
                timezone.now()
                - timedelta(minutes=1)
            ),
        )

        def handler(request):
            raise AssertionError(
                "HTTP request was not expected."
            )

        client = httpx.Client(
            transport=httpx.MockTransport(
                handler
            )
        )

        try:
            with self.assertRaisesMessage(
                TikTokPostingError,
                "reauthorization is required",
            ):
                get_valid_access_token(
                    integration_key=(
                        self.integration_key
                    ),
                    client=client,
                )
        finally:
            client.close()
