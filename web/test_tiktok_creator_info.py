from __future__ import annotations

from datetime import timedelta

import httpx
from cryptography.fernet import Fernet

from django.test import (
    TestCase,
    override_settings,
)
from django.utils import timezone

from web.models import TikTokAccountCredential
from web.services.tiktok_oauth import (
    TIKTOK_TOKEN_URL,
)
from web.services.tiktok_posting import (
    TIKTOK_CREATOR_INFO_URL,
    TikTokPostingAPIError,
    query_creator_info,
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


def creator_payload() -> dict:
    return {
        "data": {
            "creator_avatar_url":
                "https://example.test/avatar.jpg",
            "creator_username":
                "magicscorepro",
            "creator_nickname":
                "Magicscore",
            "privacy_level_options": [
                "PUBLIC_TO_EVERYONE",
                "MUTUAL_FOLLOW_FRIENDS",
                "SELF_ONLY",
            ],
            "comment_disabled": False,
            "duet_disabled": False,
            "stitch_disabled": False,
            "max_video_post_duration_sec":
                3600,
        },
        "error": {
            "code": "ok",
            "message": "",
            "log_id": "test-log",
        },
    }


@override_settings(**TEST_SETTINGS)
class TikTokCreatorInfoTests(TestCase):
    integration_key = (
        "magicscore-primary-sandbox"
    )

    def make_credential(self):
        now = timezone.now()

        credential = TikTokAccountCredential(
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
                now + timedelta(hours=1)
            ),
            refresh_token_expires_at=(
                now + timedelta(days=300)
            ),
            authorized_at=now,
        )

        credential.set_access_token(
            "access-old"
        )

        credential.set_refresh_token(
            "refresh-old"
        )

        credential.save()

        return credential

    def test_creator_info_with_fresh_token(self):
        self.make_credential()

        calls = []

        def handler(
            request: httpx.Request,
        ) -> httpx.Response:
            calls.append(str(request.url))

            self.assertEqual(
                str(request.url),
                TIKTOK_CREATOR_INFO_URL,
            )

            self.assertEqual(
                request.headers[
                    "Authorization"
                ],
                "Bearer access-old",
            )

            return httpx.Response(
                200,
                json=creator_payload(),
            )

        client = httpx.Client(
            transport=httpx.MockTransport(
                handler
            )
        )

        try:
            info = query_creator_info(
                integration_key=(
                    self.integration_key
                ),
                client=client,
            )
        finally:
            client.close()

        self.assertEqual(
            calls,
            [TIKTOK_CREATOR_INFO_URL],
        )

        self.assertEqual(
            info.creator_username,
            "magicscorepro",
        )

        self.assertEqual(
            info.creator_nickname,
            "Magicscore",
        )

        self.assertEqual(
            info.max_video_post_duration_sec,
            3600,
        )

        self.assertIn(
            "SELF_ONLY",
            info.privacy_level_options,
        )

    def test_invalid_access_token_refreshes_once(
        self,
    ):
        credential = self.make_credential()

        calls = []
        creator_attempt = 0

        def handler(
            request: httpx.Request,
        ) -> httpx.Response:
            nonlocal creator_attempt

            url = str(request.url)

            if url == TIKTOK_CREATOR_INFO_URL:
                creator_attempt += 1
                calls.append("creator")

                if creator_attempt == 1:
                    return httpx.Response(
                        401,
                        json={
                            "error": {
                                "code":
                                    "access_token_invalid",
                                "message":
                                    "invalid",
                                "log_id":
                                    "test-invalid",
                            }
                        },
                    )

                self.assertEqual(
                    request.headers[
                        "Authorization"
                    ],
                    "Bearer access-new",
                )

                return httpx.Response(
                    200,
                    json=creator_payload(),
                )

            if url == TIKTOK_TOKEN_URL:
                calls.append("refresh")

                return httpx.Response(
                    200,
                    json={
                        "access_token":
                            "access-new",
                        "refresh_token":
                            "refresh-new",
                        "open_id":
                            "open-new",
                        "scope":
                            (
                                "user.info.basic,"
                                "video.publish"
                            ),
                        "token_type":
                            "Bearer",
                        "expires_in":
                            86400,
                        "refresh_expires_in":
                            31536000,
                    },
                )

            raise AssertionError(
                f"Unexpected URL: {url}"
            )

        client = httpx.Client(
            transport=httpx.MockTransport(
                handler
            )
        )

        try:
            info = query_creator_info(
                integration_key=(
                    self.integration_key
                ),
                client=client,
            )
        finally:
            client.close()

        self.assertEqual(
            calls,
            [
                "creator",
                "refresh",
                "creator",
            ],
        )

        self.assertEqual(
            info.creator_username,
            "magicscorepro",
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

    def test_scope_error_is_not_retried(self):
        self.make_credential()

        calls = 0

        def handler(
            request: httpx.Request,
        ) -> httpx.Response:
            nonlocal calls
            calls += 1

            return httpx.Response(
                401,
                json={
                    "error": {
                        "code":
                            "scope_not_authorized",
                        "message":
                            "scope missing",
                        "log_id":
                            "test-scope",
                    }
                },
            )

        client = httpx.Client(
            transport=httpx.MockTransport(
                handler
            )
        )

        try:
            with self.assertRaises(
                TikTokPostingAPIError
            ) as context:
                query_creator_info(
                    integration_key=(
                        self.integration_key
                    ),
                    client=client,
                )
        finally:
            client.close()

        self.assertEqual(
            context.exception.code,
            "scope_not_authorized",
        )

        self.assertEqual(
            calls,
            1,
        )
