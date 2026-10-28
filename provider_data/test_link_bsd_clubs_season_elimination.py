from django.test import SimpleTestCase
from provider_data.management.commands.link_bsd_clubs_season_elimination import resolve_elimination

class SeasonEliminationTests(SimpleTestCase):
    def test_two_seasons_with_same_last_team(self):
        b={(1,2024):{"a","b"},(1,2025):{"a","b"}}
        a={(1,2024):{10,20},(1,2025):{10,20}}
        self.assertEqual(resolve_elimination(b,a,{"a":10},{20}),{"b":20})

    def test_one_season_not_enough(self):
        self.assertEqual(resolve_elimination({(1,2024):{"a","b"}},
            {(1,2024):{10,20}},{"a":10},{20}),{})

    def test_conflicting_seasons_not_verified(self):
        b={(1,2024):{"a","b"},(1,2025):{"a","b"}}
        a={(1,2024):{10,20},(1,2025):{10,30}}
        self.assertEqual(resolve_elimination(b,a,{"a":10},{20,30}),{})

    def test_missing_known_team_vetoes(self):
        self.assertEqual(resolve_elimination({(1,2024):{"a","b"},(1,2025):{"a","b"}},
            {(1,2024):{20},(1,2025):{20}},{"a":10},{20}),{})
