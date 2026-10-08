from pathlib import Path

from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from football.models import ExternalTeamId, Team
from web.services.logo_registry import TEAM_LOGO_REGISTRY
from web.services.media import resolve_team_logo, team_logo_url
from web.services.team_center import team_logo


class TeamLogoResolverTests(SimpleTestCase):
    def test_verified_hosted_asset_has_stable_public_url(self):
        first = resolve_team_logo(
            "26451",
            team_id=672,
        )
        second = resolve_team_logo(
            "26451",
            team_id=672,
        )

        self.assertEqual(first.status, "verified_hosted")
        self.assertEqual(first.url, "/static/web/team-logos/26451.png")
        self.assertEqual(second, first)

    def test_registry_asset_requires_exact_team_and_provider_identity(self):
        wrong_team = resolve_team_logo(
            "26451",
            team_id=673,
        )
        wrong_provider = resolve_team_logo(
            "999999",
            team_id=672,
        )

        self.assertNotEqual(wrong_team.status, "verified_hosted")
        self.assertNotEqual(wrong_provider.status, "verified_hosted")
        self.assertNotEqual(
            wrong_provider.url,
            "/static/web/team-logos/26451.png",
        )

    def test_broken_provider_asset_resolves_to_controlled_fallback(self):
        result = resolve_team_logo(
            "25765",
            team_id=5140,
            unavailable_ids=frozenset({"25765"}),
        )

        self.assertIsNone(result.url)
        self.assertEqual(result.status, "known_unavailable")

    def test_malformed_provider_identity_is_never_used_as_a_url(self):
        result = resolve_team_logo(
            "../../wrong-team",
            team_id=672,
        )

        self.assertIsNone(result.url)
        self.assertEqual(result.status, "missing_identity")

    def test_raw_url_must_match_verified_provider_identity(self):
        result = resolve_team_logo(
            "10777",
            team_id=1,
            raw_logo_url=(
                "https://media.api-sports.io/football/teams/999.png"
            ),
            registry={},
            unavailable_ids=frozenset(),
        )

        self.assertEqual(
            result.url,
            "https://media.api-sports.io/football/teams/10777.png",
        )

    def test_registry_records_required_provenance(self):
        entry = TEAM_LOGO_REGISTRY[672]

        self.assertTrue(entry.identity_verified)
        self.assertEqual(entry.asset_status, "verified")
        self.assertEqual(entry.usage_permission, "permitted")
        self.assertEqual(entry.license, "CC BY 4.0")
        self.assertRegex(entry.sha256, r"^[0-9a-f]{64}$")

    def test_search_script_has_runtime_broken_image_fallback(self):
        script = Path("web/static/web/global-search.js").read_text(
            encoding="utf-8"
        )
        css = Path(
            "web/static/web/magicscore-premium.css"
        ).read_text(encoding="utf-8")

        self.assertIn('results.addEventListener(\n        "error"', script)
        self.assertIn("data-team-logo-fallback", script)
        self.assertIn(".global-search-result-logo [hidden]", css)


class TeamLogoConsumerTests(TestCase):
    def test_team_consumer_uses_verified_registry_identity(self):
        team = Team.objects.create(
            id=672,
            name="Karbon Cherkasy",
            slug="karbon-cherkasy",
            raw_data={
                "api_football": {
                    "logo": (
                        "https://media.api-sports.io/football/teams/26451.png"
                    )
                }
            },
        )
        ExternalTeamId.objects.create(
            team=team,
            provider="api_football",
            external_id="26451",
        )

        self.assertEqual(
            team_logo(team),
            "/static/web/team-logos/26451.png",
        )

    def test_missing_logo_uses_initial_fallback_in_team_page(self):
        team = Team.objects.create(
            name="Fallback Athletic",
            slug="fallback-athletic",
        )

        response = self.client.get(
            reverse(
                "web:team-detail",
                kwargs={
                    "team_id": team.pk,
                    "slug": team.slug,
                },
            )
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "team-center-logo-fallback")
        self.assertNotContains(response, "team-center-logo\"")

    def test_same_identity_produces_same_url_across_resolver_calls(self):
        expected = (
            "https://media.api-sports.io/football/teams/10777.png"
        )

        self.assertEqual(team_logo_url("10777", team_id=9581), expected)
        self.assertEqual(team_logo_url("10777", team_id=9581), expected)
