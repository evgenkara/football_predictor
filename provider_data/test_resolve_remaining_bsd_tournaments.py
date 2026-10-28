from django.test import SimpleTestCase
from provider_data.management.commands.resolve_remaining_bsd_tournaments import (
    name_proof, country_scope, choose_verified_target,
)


class RemainingTournamentIdentityTests(SimpleTestCase):
    def test_season_suffix_for_competition_only(self):
        self.assertTrue(name_proof("Copa America 2024", "Copa America"))
        self.assertTrue(name_proof("World Cup Qualification AFC", "World Cup Qualification Asia"))

    def test_spelling_of_domestic_league(self):
        self.assertTrue(name_proof("Stoiximan Super League", "Super League 1"))
        self.assertFalse(name_proof("Serie A", "Serie B"))

    def test_country_boundary(self):
        self.assertTrue(country_scope("Portugal", "Portugal", {"Portugal": "Portugal"}))
        self.assertFalse(country_scope("Portugal", "World", {"Portugal": "Portugal"}))

    def test_international_world_lookup(self):
        self.assertTrue(country_scope("Asia", "World", {}))
        self.assertFalse(country_scope("Asia", "Italy", {}))

    def test_independent_fixtures_resolve_different_native_names(self):
        candidates = [("99", 501, "World", "Continental Championship")]
        result, method = choose_verified_target("42", 501, candidates, {"42": 501})
        self.assertEqual(result[1], 501)
        self.assertEqual(method, "independent_verified_fixtures")

    def test_independent_fixtures_reject_conflicting_preclaim(self):
        candidates = [("99", 501, "World", "Continental Championship")]
        result, method = choose_verified_target("42", 999, candidates, {"42": 501})
        self.assertIsNone(result)
        self.assertEqual(method, "fixture_name_or_claim_conflict")

    def test_independent_fixtures_reject_absent_country_target(self):
        result, method = choose_verified_target("42", None, [], {"42": 501})
        self.assertIsNone(result)
        self.assertEqual(method, "fixture_name_or_claim_conflict")

    def test_spanish_womens_league_explicit_alias(self):
        self.assertTrue(name_proof("Liga F", "Primera Division Femenina"))
        self.assertFalse(name_proof("Liga F", "Primera Division"))

    def test_tunisia_national_cup_explicit_alias(self):
        self.assertTrue(name_proof("Coupe de Tunisie", "Tunisian Cup"))
        self.assertFalse(name_proof("Coupe de Tunisie", "League Cup"))
