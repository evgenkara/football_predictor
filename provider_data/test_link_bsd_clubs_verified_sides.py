from django.test import SimpleTestCase
from provider_data.management.commands.link_bsd_clubs_verified_sides import candidates_from_links

class VerifiedSidesTests(SimpleTestCase):
    def test_two_distinct_fixtures_same_side_identity(self):
        self.assertEqual(candidates_from_links([
            (1,"bsd1","bsd2",10,20),(2,"bsd1","bsd3",10,30),
        ])["bsd1"],10)

    def test_single_fixture_does_not_verify(self):
        self.assertNotIn("bsd1",candidates_from_links([(1,"bsd1","bsd2",10,20)]))

    def test_contradictory_side_proof_rejected(self):
        self.assertNotIn("bsd1",candidates_from_links([
            (1,"bsd1","bsd2",10,20),(2,"bsd1","bsd3",11,30)
        ]))

    def test_duplicate_rows_same_match_do_not_count(self):
        self.assertNotIn("bsd1",candidates_from_links([
            (1,"bsd1","bsd2",10,20),(1,"bsd1","bsd2",10,20)
        ]))
