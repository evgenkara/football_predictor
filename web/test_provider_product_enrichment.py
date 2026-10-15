"""Rendered provider-native fields are verified, local and optional."""
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from football.models import (
    ExternalTeamId, Match, Season, Team, Tournament,
)
from provider_data.product_delivery import identity_hash
from provider_data.product_models import ProviderProductEntity
from web.services.provider_product_enrichment import (
    enrich_official_api_squad, fill_match_venue_referee, team_stadium,
)
from web.services.team_center import build_team_center, team_url


class ProductNativePresentationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.team = Team.objects.create(name="Test Team", slug="test-team")
        cls.away = Team.objects.create(name="Visitor FC", slug="visitor-fc")
        cls.league = Tournament.objects.create(name="Demo League")
        cls.season = Season.objects.create(
            tournament=cls.league, name="2026/27",
        )
        cls.match = Match.objects.create(
            home_team=cls.team, away_team=cls.away,
            tournament=cls.league, season=cls.season,
            start_timestamp=timezone.now(),
            status="scheduled",
        )

    def native(self, provider, kind, native_id, endpoint, data,
               *, canonical_model="", canonical_id=None, n=1):
        return ProviderProductEntity.objects.create(
            identity_hash=identity_hash(
                provider, kind, native_id, endpoint,
            ),
            provider_slug=provider,
            entity_type=kind, external_id=str(native_id),
            source_endpoint=endpoint, source_pointer="/response/0",
            source_observation_id=n, source_receipt_id=n,
            observed_at=timezone.now(), raw_sha256="a" * 64,
            data=data, canonical_model=canonical_model,
            canonical_id=canonical_id,
        )

    def test_verified_stadium_from_native_team_json(self):
        self.native(
            "api_football", "team", "701", "/teams",
            {"team": {"id": 701, "name": "Test Team"},
             "venue": {"name": "Test Arena", "city": "Kyiv",
                       "capacity": 14800, "surface": "grass"}},
            canonical_model="football.team", canonical_id=self.team.pk,
        )
        stadium = team_stadium(self.team)
        self.assertEqual(stadium["name"], "Test Arena")
        self.assertEqual(stadium["capacity"], 14800)
        self.assertEqual(stadium["source"], "API-Football")
        self.assertIsNone(team_stadium(self.away))

        # The existing Team Center context and HTML actually consume it.
        center = build_team_center(self.team)
        self.assertEqual(center["stadium"]["name"], "Test Arena")
        page = self.client.get(team_url(self.team))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Test Arena")

    def test_team_api_stadium_is_optional_without_changing_v1_contract(self):
        url = reverse("api_v1:team-detail", kwargs={"team_id": self.team.pk})
        before = self.client.get(url)
        self.assertEqual(before.status_code, 200)
        self.assertNotIn("stadium", before.json()["team"])

        self.native(
            "api_football", "team", "701", "/teams",
            {"team": {"id": 701},
             "venue": {"name": "Verified Arena", "city": "Kyiv"}},
            canonical_model="football.team", canonical_id=self.team.pk,
        )
        after = self.client.get(url)
        self.assertEqual(after.status_code, 200)
        self.assertEqual(after.json()["team"]["stadium"]["name"], "Verified Arena")

    def test_team_identity_from_existing_canonical_external_id(self):
        ExternalTeamId.objects.create(
            team=self.team, provider="api_football",
            external_id="702",
        )
        self.native(
            "api_football", "team", "702", "/teams",
            {"team": {"id": 702},
             "venue": {"name": "Mapped Field", "capacity": 8000}},
        )
        self.assertEqual(team_stadium(self.team)["name"], "Mapped Field")
        self.assertIsNone(team_stadium(self.away))

    def test_native_mismatch_never_enriches_wrong_team(self):
        self.native(
            "api_football", "team", "703", "/teams",
            {"team": {"id": 999}, "venue": {"name": "Wrong Club"}},
            canonical_model="football.team", canonical_id=self.team.pk,
        )
        self.assertIsNone(team_stadium(self.team))

    def test_player_height_weight_exact_id_only(self):
        self.native(
            "api_football", "player", "201", "/players/profiles",
            {"player": {"id": 201, "height": "183 cm",
                        "weight": "78 kg", "name": "Exact Player"}},
        )
        self.native(
            "api_football", "player", "202", "/players/profiles",
            {"player": {"id": 404, "height": "200 cm",
                        "weight": "100 kg"}},
        )
        squad = [
            {"id": 201, "name": "Exact Player"},
            {"id": 202, "name": "Other Player"},
        ]
        enriched = enrich_official_api_squad(squad)
        self.assertEqual(enriched[0]["height"], "183 cm")
        self.assertEqual(enriched[0]["weight"], "78 kg")
        self.assertNotIn("height", enriched[1])
        self.assertNotIn("height", squad[0])  # source squad unchanged

    def test_match_receipt_fills_only_missing_facts(self):
        self.native(
            "api_football", "match", "411", "/fixtures",
            {"fixture": {
                "id": 411,
                "venue": {"id": 31, "name": "Main Stadium"},
                "referee": "Referee Official",
            }},
            canonical_model="football.match", canonical_id=self.match.pk,
        )
        empty = {"venue": "", "referee": ""}
        result = fill_match_venue_referee(self.match, empty)
        self.assertEqual(result["venue"], "Main Stadium")
        self.assertEqual(result["referee"], "Referee Official")

        existing = {"venue": "Preferred Ground", "referee": "Trusted Referee"}
        filled = fill_match_venue_referee(self.match, existing)
        self.assertEqual(filled, existing)

        # Never cross-join a second canonical match with the same team/date.
        second = Match.objects.create(
            home_team=self.team, away_team=self.away,
            tournament=self.league, season=self.season,
            start_timestamp=timezone.now(), status="scheduled",
        )
        other = fill_match_venue_referee(second, {"venue": "", "referee": ""})
        self.assertEqual(other, {"venue": "", "referee": ""})
