from django.test import SimpleTestCase
from provider_data.management.commands.link_bsd_clubs_core_alias import (
    club_core, exact_core, select_unique_core,
)
class ClubCoreTests(SimpleTestCase):
    def test_generic_prefixes(self):
        for left,right in (
            ("CD Sonseca","Sonseca"),
            ("SSC Napoli","Napoli"),
            ("RC Lens","Lens"),
            ("FC København","København"),
            ("KFC Merelbeke","Merelbeke"),
            ("1. FC Gievenbeck","Gievenbeck"),
            ("AS Rosador","Rosador"),
        ):
            with self.subTest(left=left):
                self.assertTrue(exact_core(left,right))

    def test_identity_distinctions_preserved(self):
        for left,right in (
            ("Club Brugge U23","Club Brugge U19"),
            ("Getafe B","Getafe"),
            ("KRC Genk","KRC Gent"),
            ("Real Madrid Castilla U21","Real Madrid U19"),
            ("FC Honka/3","FC Honka"),
        ):
            with self.subTest(left=left):
                self.assertFalse(exact_core(left,right))

    def test_identical_short_core_not_auto_merged(self):
        self.assertFalse(exact_core("AB","AB"))

    def test_unique_reverse_identity(self):
        self.assertEqual(select_unique_core(
            {"one":"CD Sonseca","two":"SC Lattes"},
            [(1,"Sonseca",""),(2,"Lattes","")]),{"one":1,"two":2})
        self.assertEqual(select_unique_core(
            {"one":"CD Sonseca","two":"SC Sonseca"},
            [(1,"Sonseca","")]),{})
