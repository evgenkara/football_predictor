"""Native Player Center results in existing site search; DB only, no HTTP."""
from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import override

from provider_data.models import Provider, ProviderEntityLink
from provider_data.product_models import ProviderProductEntity


class PlayerGlobalSearchTests(TestCase):
    def card(self, native_id, name, *, source="/players/profiles",
             wrapper=True, observed_offset=0, actual_id=None,
             provider="api_football", identity_index=1):
        data = {
            "id": actual_id if actual_id is not None else native_id,
            "name": name,
            "firstname": name.split()[0],
            "lastname": name.split()[-1],
            "nationality": "Slovenia",
        }
        # Search now uses the provider-native name ledger to avoid large
        # archive-wide JSONB scans. Model both persisted sources here.
        source_registry, _ = Provider.objects.get_or_create(
            slug=provider, defaults={"name": provider},
        )
        ProviderEntityLink.objects.update_or_create(
            provider=source_registry,
            entity_type="player",
            external_id=str(native_id),
            defaults={"external_name": name},
        )
        return ProviderProductEntity.objects.create(
            identity_hash=f"{identity_index:064x}",
            provider_slug=provider,
            entity_type="player",
            external_id=str(native_id),
            source_endpoint=source,
            source_observation_id=identity_index,
            source_receipt_id=identity_index,
            observed_at=timezone.now() + timedelta(seconds=observed_offset),
            raw_sha256="a" * 64,
            data={"player": data} if wrapper else data,
        )

    def results(self, q, lang="ru"):
        with override(lang):
            response = self.client.get(reverse("web:search-api"), {"q": q})
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_native_player_found_by_name_and_family_name_in_all_locales(self):
        self.card(1040, "Jan Oblak")
        for lang in ("ru", "uk", "en"):
            with self.subTest(lang=lang):
                players = self.results("Oblak", lang)["players"]
                self.assertEqual(len(players), 1)
                self.assertEqual(players[0]["id"], 1040)
                self.assertEqual(players[0]["url"], "/player/1040/")
                self.assertEqual(players[0]["name"], "Jan Oblak")
                self.assertIn("/football/players/1040.png", players[0]["photo"])

    def test_squad_only_card_is_searchable_with_exact_native_id(self):
        self.card(209, "Young Forward", wrapper=False,
                  source="/players/squads")
        self.assertEqual(
            self.results("Forward")["players"][0]["url"], "/player/209/"
        )

    def test_season_scopes_deduplicate_one_player_and_rank_exact_first(self):
        self.card(34, "Cristian Silva", source="/players", identity_index=1)
        self.card(34, "Cristian Silva", source="/players/profiles",
                  identity_index=2, observed_offset=10)
        self.card(56, "Silva Christian", identity_index=3)
        players = self.results("Cristian Silva")["players"]
        self.assertEqual([player["id"] for player in players], [34])

    def test_bad_provider_and_mismatched_native_identity_are_not_exposed(self):
        self.card(55, "Impostor Defender", actual_id=999)
        self.card(56, "Impostor Defender", identity_index=2,
                  provider="bsd_football")
        self.assertEqual(self.results("Impostor")["players"], [])

    def test_empty_short_query_keeps_same_api_schema(self):
        result = self.results("x")
        self.assertEqual(result["players"], [])
        self.assertEqual(result["teams"], [])
        self.assertEqual(result["matches"], [])

    def test_unknown_player_does_not_fabricate_a_profile(self):
        self.assertEqual(self.results("Nonexistent Person")["players"], [])

    def test_profile_search_keeps_team_match_api_compatible(self):
        self.card(778, "Example Goalkeeper")
        result = self.results("Goalkeeper")
        self.assertEqual(result["players"][0]["url"], "/player/778/")
        self.assertIsInstance(result["teams"], list)
        self.assertIsInstance(result["matches"], list)
