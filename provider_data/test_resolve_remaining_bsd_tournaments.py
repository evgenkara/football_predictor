from django.test import SimpleTestCase
from provider_data.management.commands.resolve_remaining_bsd_tournaments import (
    name_proof, country_scope,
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
