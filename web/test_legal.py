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


    def test_public_pricing_page(self):
        response = self.client.get(reverse("web:pricing"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "PRO — $6 в месяц")
        self.assertContains(response, "Реальные платежи пока недоступны")
        self.assertContains(response, "support@magicscore.pro")
        self.assertContains(response, reverse("web:refund-policy"))

    def test_refund_policy(self):
        response = self.client.get(reverse("web:refund-policy"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Политика возвратов")
        self.assertContains(response, "https://www.paddle.com/legal/refund-policy")
        self.assertContains(response, "support@magicscore.pro")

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
