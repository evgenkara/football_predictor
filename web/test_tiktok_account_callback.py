from django.test import SimpleTestCase
from django.urls import reverse


class TikTokAccountCallbackTests(SimpleTestCase):
    def test_account_callback_is_publicly_available(self):
        response = self.client.get(
            reverse("web:tiktok-account-callback")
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

    def test_account_callback_does_not_reflect_parameters(self):
        response = self.client.get(
            reverse("web:tiktok-account-callback"),
            {
                "code": "DO_NOT_LEAK",
                "state": "DO_NOT_LEAK_STATE",
            },
        )

        body = response.content.decode()

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("DO_NOT_LEAK", body)
        self.assertNotIn("DO_NOT_LEAK_STATE", body)
