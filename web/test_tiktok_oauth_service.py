from urllib.parse import parse_qs, urlparse

import httpx
from django.test import SimpleTestCase

from web.services.tiktok_oauth import (
    TIKTOK_TOKEN_URL,
    TikTokOAuthError,
    build_authorization_url,
    exchange_authorization_code,
)


class TikTokOAuthServiceTests(SimpleTestCase):
    def test_authorization_url(self):
        url = build_authorization_url(
            client_key="client-key",
            redirect_uri=(
                "https://magicscore.pro/"
                "tiktok/account/callback/"
            ),
            scopes=["video.publish"],
            state="STATE123",
        )

        parsed = urlparse(url)
        params = parse_qs(parsed.query)

        self.assertEqual(
            parsed.scheme,
            "https",
        )
        self.assertEqual(
            parsed.netloc,
            "www.tiktok.com",
        )
        self.assertEqual(
            parsed.path,
            "/v2/auth/authorize/",
        )

        self.assertEqual(
            params["client_key"],
            ["client-key"],
        )
        self.assertEqual(
            params["response_type"],
            ["code"],
        )
        self.assertEqual(
            params["scope"],
            ["video.publish"],
        )
        self.assertEqual(
            params["state"],
            ["STATE123"],
        )

    def test_code_exchange_uses_form_body(self):
        captured = {}

        def handler(request):
            captured["request"] = request

            return httpx.Response(
                200,
                json={
                    "access_token": "ACCESS_SECRET",
                    "expires_in": 86400,
                    "open_id": "OPEN123",
                    "refresh_expires_in": 31536000,
                    "refresh_token": "REFRESH_SECRET",
                    "scope": "video.publish",
                    "token_type": "Bearer",
                },
            )

        transport = httpx.MockTransport(
            handler
        )

        with httpx.Client(
            transport=transport
        ) as client:
            result = exchange_authorization_code(
                code="AUTH_CODE",
                client_key="CLIENT_KEY",
                client_secret="CLIENT_SECRET",
                redirect_uri=(
                    "https://magicscore.pro/"
                    "tiktok/account/callback/"
                ),
                client=client,
            )

        request = captured["request"]

        self.assertEqual(
            str(request.url),
            TIKTOK_TOKEN_URL,
        )

        self.assertTrue(
            request.headers[
                "content-type"
            ].startswith(
                "application/x-www-form-urlencoded"
            )
        )

        body = request.content.decode()

        self.assertIn(
            "grant_type=authorization_code",
            body,
        )

        self.assertIn(
            "client_key=CLIENT_KEY",
            body,
        )

        self.assertIn(
            "client_secret=CLIENT_SECRET",
            body,
        )

        self.assertEqual(
            result["open_id"],
            "OPEN123",
        )

    def test_token_endpoint_error_is_safe(self):
        def handler(request):
            return httpx.Response(
                400,
                json={
                    "error": "invalid_request",
                    "error_description":
                        "DO_NOT_EXPOSE_SECRET_VALUE",
                },
            )

        transport = httpx.MockTransport(
            handler
        )

        with httpx.Client(
            transport=transport
        ) as client:
            with self.assertRaises(
                TikTokOAuthError
            ) as context:
                exchange_authorization_code(
                    code="AUTH_CODE",
                    client_key="CLIENT_KEY",
                    client_secret=(
                        "CLIENT_SECRET_DO_NOT_EXPOSE"
                    ),
                    redirect_uri=(
                        "https://magicscore.pro/"
                        "tiktok/account/callback/"
                    ),
                    client=client,
                )

        message = str(context.exception)

        self.assertNotIn(
            "CLIENT_SECRET_DO_NOT_EXPOSE",
            message,
        )

        self.assertNotIn(
            "DO_NOT_EXPOSE_SECRET_VALUE",
            message,
        )

    def test_incomplete_success_payload_is_rejected(self):
        def handler(request):
            return httpx.Response(
                200,
                json={
                    "access_token": "ACCESS",
                },
            )

        transport = httpx.MockTransport(
            handler
        )

        with httpx.Client(
            transport=transport
        ) as client:
            with self.assertRaises(
                TikTokOAuthError
            ):
                exchange_authorization_code(
                    code="AUTH_CODE",
                    client_key="CLIENT_KEY",
                    client_secret="CLIENT_SECRET",
                    redirect_uri=(
                        "https://magicscore.pro/"
                        "tiktok/account/callback/"
                    ),
                    client=client,
                )
