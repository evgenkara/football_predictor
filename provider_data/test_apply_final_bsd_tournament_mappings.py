from django.test import SimpleTestCase
from provider_data.management.commands.apply_final_bsd_tournament_mappings import PAIRINGS


class FinalTournamentMappingsTests(SimpleTestCase):
    def test_exact_expected_native_ids(self):
        self.assertEqual([(r[0], r[1]) for r in PAIRINGS],
                         [("20", "262"), ("48", "511"), ("72", "254")])

    def test_mexico_is_phase_not_second_league(self):
        self.assertEqual(PAIRINGS[0][4:], ("phase", "Clausura"))
        self.assertTrue(all(r[4] == "tournament" for r in PAIRINGS[1:]))

    def test_distinct_countries_and_api_names(self):
        self.assertEqual([(r[2], r[3]) for r in PAIRINGS],
                         [("Mexico", "Liga MX"), ("Tunisia", "Cup"),
                          ("USA", "NWSL Women")])
