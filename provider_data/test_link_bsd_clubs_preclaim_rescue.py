from django.test import SimpleTestCase
from provider_data.management.commands.link_bsd_clubs_preclaim_rescue import verify_preclaim

class PreclaimRescueTests(SimpleTestCase):
    def test_two_independent_safe_matches_confirm_claim(self):
        self.assertEqual(verify_preclaim(17,{17},{12,13},True,False),
            "two_verified_safe_official_fixtures")

    def test_one_safe_match_is_not_enough_without_core(self):
        self.assertIsNone(verify_preclaim(17,{17},{12},True,False))

    def test_official_participation_and_distinctive_core(self):
        self.assertEqual(verify_preclaim(17,set(),set(),True,True),
            "distinctive_official_name_core_and_preclaim")

    def test_friendly_only_cannot_confirm(self):
        self.assertIsNone(verify_preclaim(17,set(),set(),False,True))

    def test_conflicting_safe_fixture_veto_even_when_name_matches(self):
        self.assertIsNone(verify_preclaim(17,{44},{12,13},True,True))

    def test_no_preclaim_never_promoted(self):
        self.assertIsNone(verify_preclaim(None,{17},{12,13},True,True))
