from django.test import SimpleTestCase
from provider_data.management.commands.link_bsd_clubs_fuzzy import (
    similarity, rank_unique,
)

class FuzzyClubTests(SimpleTestCase):
    def test_accents_and_club_prefixes(self):
        self.assertGreaterEqual(similarity("FC Atletico Norte","Atlético Norte"),.88)

    def test_exact_unique(self):
        self.assertEqual(rank_unique([(10,.99),(11,.79)]),10)

    def test_low_score_rejected(self):
        self.assertIsNone(rank_unique([(10,.85),(11,.50)]))

    def test_close_rivals_rejected(self):
        self.assertIsNone(rank_unique([(10,.94),(11,.91)]))

    def test_empty_names(self):
        self.assertEqual(similarity("",""),0.0)
