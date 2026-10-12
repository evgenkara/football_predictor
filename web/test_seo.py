from pathlib import Path
import os
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from football.models import Team


class TechnicalSeoTests(TestCase):

    def test_robots_txt(self):
        response = self.client.get(
            reverse("web:robots")
        )

        self.assertEqual(
            response.status_code,
            200,
        )

        self.assertEqual(
            response["Content-Type"],
            "text/plain; charset=utf-8",
        )

        self.assertContains(
            response,
            "User-agent: *",
        )

        self.assertContains(
            response,
            "Disallow: /api/",
        )

        self.assertContains(
            response,
            (
                "Sitemap: "
                "https://magicscore.pro/"
                "sitemap.xml"
            ),
        )


    def test_sitemap_index(self):
        response = self.client.get(
            reverse(
                "web:sitemap-index"
            )
        )

        self.assertEqual(
            response.status_code,
            200,
        )

        self.assertContains(
            response,
            (
                "https://magicscore.pro/"
                "sitemap-static.xml"
            ),
        )


    def test_static_sitemap_contains_home(self):
        response = self.client.get(
            reverse(
                "web:sitemap-static"
            )
        )

        self.assertEqual(
            response.status_code,
            200,
        )

        self.assertContains(
            response,
            "<loc>https://magicscore.pro/</loc>",
            html=False,
        )


    def test_team_sitemap_uses_canonical_team_url(self):
        team = Team.objects.create(
            name="Magic Test FC"
        )

        response = self.client.get(
            reverse(
                "web:sitemap-teams",
                kwargs={"page": 1},
            )
        )

        self.assertEqual(
            response.status_code,
            200,
        )

        expected = (
            "https://magicscore.pro"
            + reverse(
                "web:team-detail",
                kwargs={
                    "team_id": team.pk,
                    "slug": "magic-test-fc",
                },
            )
        )

        self.assertContains(
            response,
            expected,
        )


    def test_team_sitemap_handles_non_ascii_team_name(self):
        team = Team.objects.create(
            name="Динамо Київ"
        )

        response = self.client.get(
            reverse(
                "web:sitemap-teams",
                kwargs={"page": 1},
            )
        )

        self.assertEqual(
            response.status_code,
            200,
        )

        expected = (
            "https://magicscore.pro"
            + reverse(
                "web:team-detail",
                kwargs={
                    "team_id": team.pk,
                    "slug": f"team-{team.pk}",
                },
            )
        )

        self.assertContains(
            response,
            expected,
        )


    def test_home_has_indexable_seo_metadata(self):
        response = self.client.get(
            reverse("web:home")
        )

        self.assertEqual(
            response.status_code,
            200,
        )

        self.assertContains(
            response,
            (
                '<link rel="canonical" '
                'href="https://magicscore.pro/">'
            ),
            html=True,
        )

        self.assertContains(
            response,
            "Футбол сегодня",
        )

        self.assertContains(
            response,
            "index,follow",
        )

        self.assertContains(
            response,
            "Organization",
        )


    def test_account_login_is_noindex(self):
        response = self.client.get(
            reverse(
                "web:account-login"
            )
        )

        self.assertEqual(
            response.status_code,
            200,
        )

        self.assertContains(
            response,
            "noindex,nofollow",
        )


    def test_query_string_is_not_in_canonical(self):
        response = self.client.get(
            reverse("web:home"),
            {
                "date": "2026-09-21",
            },
        )

        self.assertEqual(
            response.status_code,
            200,
        )

        self.assertContains(
            response,
            (
                'href="https://magicscore.pro/"'
            ),
        )

        self.assertNotContains(
            response,
            (
                "https://magicscore.pro/"
                "?date="
            ),
        )


    def test_ga_is_only_rendered_when_configured(self):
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
            r"G\u002DTEST123",
        )

        self.assertContains(
            response,
            "analytics-consent.js",
        )

        self.assertContains(
            response,
            "Разрешить аналитику",
        )

        analytics_js = Path(
            "web/static/web/analytics-consent.js"
        ).read_text()

        self.assertIn(
            '"consent"',
            analytics_js,
        )

        self.assertIn(
            '"default"',
            analytics_js,
        )

        self.assertIn(
            "initialAnalyticsStorage",
            analytics_js,
        )

        self.assertIn(
            '? "granted"',
            analytics_js,
        )

        self.assertIn(
            ': "denied"',
            analytics_js,
        )

        self.assertIn(
            '"https://www.googletagmanager.com/"',
            analytics_js,
        )
