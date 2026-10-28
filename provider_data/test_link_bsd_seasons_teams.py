from django.test import SimpleTestCase
from provider_data.management.commands.link_bsd_seasons_teams import (
    unique_targets, season_year,
)


class HierarchicalSeasonsTeamsTests(SimpleTestCase):
    def test_unique_parent_constrained_season(self):
        self.assertEqual(unique_targets({1:{101},2:{102}}),{1:101,2:102})

    def test_competing_provider_ids_do_not_share_target(self):
        self.assertEqual(unique_targets({1:{101},2:{101}}),{})

    def test_ambiguous_season_refused(self):
        self.assertEqual(unique_targets({1:{101,102}}),{})

    def test_different_season_spans_not_equated(self):
        self.assertNotEqual(season_year("2024"),season_year("2024/25"))
