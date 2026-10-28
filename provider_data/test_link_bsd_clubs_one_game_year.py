from django.test import SimpleTestCase
from provider_data.management.commands.link_bsd_clubs_one_game_year import (
    identify_single_game,
)

class OneGameYearTests(SimpleTestCase):
    def test_known_home_resolves_away_in_one_fixture(self):
        self.assertEqual(identify_single_game(
            "known","missing",2,1,10,20,2,1,{"known":10}),
            ("missing",20))

    def test_known_away_resolves_home(self):
        self.assertEqual(identify_single_game(
            "missing","known",1,0,21,11,1,0,{"known":11}),
            ("missing",21))

    def test_different_score_never_resolves(self):
        self.assertIsNone(identify_single_game(
            "known","missing",2,1,10,20,3,1,{"known":10}))

    def test_wrong_known_side_never_resolves(self):
        self.assertIsNone(identify_single_game(
            "known","missing",2,1,10,20,2,1,{"known":11}))

    def test_no_anchor_never_resolves(self):
        self.assertIsNone(identify_single_game(
            "one","two",2,1,10,20,2,1,{}))
