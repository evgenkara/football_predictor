from django.test import SimpleTestCase
from provider_data.management.commands.resolve_bsd_hierarchy import unique_assignments


class HierarchyIdentityTests(SimpleTestCase):
    def test_reciprocal_club_assignment(self):
        self.assertEqual(unique_assignments(
            {"bsd1":"Flamengo","bsd2":"Palmeiras"},
            {11:{"Flamengo"},12:{"Palmeiras"}}),
            {"bsd1":11,"bsd2":12})

    def test_ambiguous_name_blocks_link(self):
        self.assertEqual(unique_assignments(
            {"bsd1":"United","bsd2":"United"},
            {11:{"United"}}), {})

    def test_ambiguous_target_blocks_link(self):
        self.assertEqual(unique_assignments(
            {"bsd1":"United"},
            {11:{"United"},12:{"United"}}), {})

    def test_accent_case_normalization(self):
        self.assertEqual(unique_assignments(
            {"bsd1":"São Paulo FC"}, {11:{"Sao Paulo FC"}}), {"bsd1":11})
