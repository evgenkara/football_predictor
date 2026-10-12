import os
from pathlib import Path
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse


class ProductAnalyticsTests(TestCase):

    def test_home_exposes_product_event(self):
        with patch.dict(
            os.environ,
            {
                "GA_MEASUREMENT_ID":
                    "G-TEST123",
            },
        ):
            response = self.client.get(
                reverse("web:home")
            )

        self.assertEqual(
            response.status_code,
            200,
        )

        self.assertContains(
            response,
            '"home_view"',
        )

        self.assertContains(
            response,
            "product-analytics.js",
        )


    def test_consent_and_product_js_contract(self):
        consent_js = Path(
            "web/static/web/"
            "analytics-consent.js"
        ).read_text()

        product_js = Path(
            "web/static/web/"
            "product-analytics.js"
        ).read_text()

        self.assertIn(
            'initialAnalyticsStorage',
            consent_js,
        )

        self.assertIn(
            'analytics_storage:',
            consent_js,
        )

        self.assertIn(
            'magicscore:analytics-ready',
            consent_js,
        )

        self.assertIn(
            '"match_open"',
            Path(
                "web/templatetags/seo.py"
            ).read_text(),
        )

        self.assertIn(
            '"sign_up_submit"',
            product_js,
        )

        self.assertIn(
            '"upgrade_click"',
            product_js,
        )
