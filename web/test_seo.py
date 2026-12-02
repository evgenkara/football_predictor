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


    def _saved_player(self, native_id, name, *, provider="api_football",
                      actual_id=None):
        from django.utils import timezone
        from provider_data.product_delivery import identity_hash
        from provider_data.product_models import ProviderProductEntity

        endpoint = "/players/profiles"
        return ProviderProductEntity.objects.create(
            identity_hash=identity_hash(
                provider, "player", native_id, endpoint,
            ),
            provider_slug=provider, entity_type="player",
            external_id=str(native_id), source_endpoint=endpoint,
            source_pointer="/response/0",
            source_observation_id=native_id,
            source_receipt_id=native_id,
            observed_at=timezone.now(),
            raw_sha256="a" * 64,
            data={"player": {
                "id": native_id if actual_id is None else actual_id,
                "name": name,
            }},
        )

    def test_players_sitemap_lists_only_renderable_native_profiles(self):
        self._saved_player(701, "Real First Player")
        self._saved_player(702, "Real Second Player")
        self._saved_player(703, "", provider="api_football")
        self._saved_player(704, "Wrong Native ID", actual_id=999)
        self._saved_player(705, "Foreign Provider", provider="bsd_football")

        index = self.client.get(reverse("web:sitemap-index"))
        self.assertContains(
            index, "https://magicscore.pro/sitemap-players-1.xml",
        )
        self.assertNotContains(index, "sitemap-players-2.xml")

        page = self.client.get(reverse(
            "web:sitemap-players", kwargs={"page": 1},
        ))
        self.assertEqual(page.status_code, 200)
        self.assertEqual(
            page["Cache-Control"], "public, max-age=3600",
        )
        for pid in (701, 702):
            self.assertContains(
                page, f"<loc>https://magicscore.pro/player/{pid}/</loc>",
                html=False,
            )
            self.assertEqual(self.client.get(f"/player/{pid}/").status_code, 200)
        for pid in (703, 704, 705):
            self.assertNotContains(page, f"/player/{pid}/")
        self.assertNotContains(page, "/players/api-football/")
        self.assertEqual(self.client.get(reverse(
            "web:sitemap-players", kwargs={"page": 2},
        )).status_code, 404)

    def test_players_sitemap_empty_or_paginated_by_actual_profile_count(self):
        self.assertNotContains(
            self.client.get(reverse("web:sitemap-index")),
            "sitemap-players-1.xml",
        )
        self.assertEqual(self.client.get(reverse(
            "web:sitemap-players", kwargs={"page": 1},
        )).status_code, 404)

        for pid in (13, 7, 9):
            self._saved_player(pid, f"Real Player {pid}")

        with patch("web.seo_views.SITEMAP_PAGE_SIZE", 2):
            index = self.client.get(reverse("web:sitemap-index"))
            self.assertContains(index, "sitemap-players-1.xml")
            self.assertContains(index, "sitemap-players-2.xml")

            first = self.client.get(reverse(
                "web:sitemap-players", kwargs={"page": 1},
            )).content.decode("utf-8")
            second = self.client.get(reverse(
                "web:sitemap-players", kwargs={"page": 2},
            )).content.decode("utf-8")
        self.assertIn("/player/7/", first)
        self.assertIn("/player/9/", first)
        self.assertNotIn("/player/13/", first)
        self.assertIn("/player/13/", second)
        self.assertNotIn("/player/9/", second)

    def test_sitemap_sql_native_identity_matches_direct_squad_and_wrapped_profiles(self):
        from django.utils import timezone
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        from provider_data.product_delivery import identity_hash
        from provider_data.product_models import ProviderProductEntity
        from web.seo_views import _published_native_player_ids

        def save(native_id, endpoint, data, *, provider="api_football"):
            ProviderProductEntity.objects.create(
                identity_hash=identity_hash(
                    provider, "player", str(native_id), endpoint,
                ),
                provider_slug=provider,
                entity_type="player",
                external_id=str(native_id),
                source_endpoint=endpoint,
                source_pointer="/response/0",
                source_observation_id=1000 + int(native_id),
                source_receipt_id=1000 + int(native_id),
                observed_at=timezone.now(),
                raw_sha256="c" * 64,
                data=data,
            )

        save(701, "/players/profiles",
             {"player": {"id": 701, "name": "Profile name"}})
        save(701, "/players/squads",
             {"id": 701, "name": "Duplicate valid squad identity"})
        save(702, "/players/squads",
             {"id": 702, "name": "Direct squad"})
        save(703, "product_sync/api_football_current_squad",
             {"id": 703, "name": "Delivered current squad"})
        save(704, "product_sync/api_football_match_detail",
             {"id": 704, "name": "Delivered match detail"})
        save(705, "/players",
             {"player": {"id": 705, "name": "   "}})
        save(706, "/players/squads",
             {"id": 999, "name": "Wrong ID"})
        save(707, "/fixtures/lineups",
             {"player": {"id": 707, "name": "Lineup name"}})
        save(708, "/teams",
             {"player": {"id": 708, "name": "Unsupported endpoint"}})
        save(709, "/players/profiles",
             {"player": {"id": 709, "name": "Foreign provider"}},
             provider="bsd_football")
        with CaptureQueriesContext(connection) as queries:
            ids = _published_native_player_ids()
        self.assertEqual(ids, [701, 702, 703, 704, 707])
        self.assertEqual(len(queries), 1)
        self.assertNotIn('"data"', queries[0]["sql"].split(" FROM ")[0])

        index = self.client.get(reverse("web:sitemap-index"))
        self.assertContains(index, "sitemap-players-1.xml")
        page = self.client.get(reverse(
            "web:sitemap-players", kwargs={"page": 1},
        )).content.decode("utf-8")
        for pid in ids:
            self.assertIn(f"/player/{pid}/", page)
        for pid in (705, 706, 708, 709):
            self.assertNotIn(f"/player/{pid}/", page)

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

        self.assertContains(response, 'noindex,follow')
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
