from django.test import SimpleTestCase
from django.urls import reverse


class TikTokOAuthCallbackTests(SimpleTestCase):
    def test_callback_is_publicly_available(self):
        response = self.client.get(
            reverse("web:tiktok-oauth-callback")
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            "Magicscore TikTok authorization endpoint is available.",
        )
        self.assertEqual(
            response["Cache-Control"],
            "no-store, no-cache, must-revalidate, max-age=0",
        )
        self.assertEqual(
            response["X-Robots-Tag"],
            "noindex, nofollow, noarchive",
        )

    def test_callback_does_not_reflect_oauth_parameters(self):
        response = self.client.get(
            reverse("web:tiktok-oauth-callback"),
            {
                "code": "DO_NOT_ECHO_CODE",
                "auth_code": "DO_NOT_ECHO_AUTH_CODE",
                "state": "DO_NOT_ECHO_STATE",
            },
        )

        body = response.content.decode()

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("DO_NOT_ECHO_CODE", body)
        self.assertNotIn("DO_NOT_ECHO_AUTH_CODE", body)
        self.assertNotIn("DO_NOT_ECHO_STATE", body)

    def test_callback_supports_head(self):
        response = self.client.head(
            reverse("web:tiktok-oauth-callback")
        )

        self.assertEqual(response.status_code, 200)

    def test_callback_rejects_post(self):
        response = self.client.post(
            reverse("web:tiktok-oauth-callback")
        )

        self.assertEqual(response.status_code, 405)
