from django.test import TestCase
from django.urls import reverse


class LegalPagesTests(TestCase):

    def test_privacy_policy_renders(self):
        response = self.client.get(
            reverse(
                "web:privacy-policy"
            )
        )

        self.assertEqual(
            response.status_code,
            200,
        )

        self.assertContains(
            response,
            "Политика конфиденциальности",
        )

        self.assertContains(
            response,
            "Google Analytics",
        )


    def test_cookie_policy_renders(self):
        response = self.client.get(
            reverse(
                "web:cookie-policy"
            )
        )

        self.assertEqual(
            response.status_code,
            200,
        )

        self.assertContains(
            response,
            "Политика Cookies",
        )

        self.assertContains(
            response,
            "magicscore.analytics_consent.v1",
        )


    def test_legacy_article_returns_gone(self):
        response = self.client.get(
            "/article/old-health-post/"
        )

        self.assertEqual(
            response.status_code,
            410,
        )

        self.assertEqual(
            response["X-Robots-Tag"],
            "noindex, nofollow",
        )


    def test_legacy_category_returns_gone(self):
        response = self.client.get(
            "/category/health/"
        )

        self.assertEqual(
            response.status_code,
            410,
        )
