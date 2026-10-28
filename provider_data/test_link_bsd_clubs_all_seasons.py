from django.test import SimpleTestCase
from provider_data.management.commands.link_bsd_clubs_all_seasons import (
    memberships, reciprocal_unique, alias_key, extended_alias_key,
)


class AllSeasonsClubsTests(SimpleTestCase):
    def test_unmapped_seasons_do_not_block_source_membership(self):
        leagues={"99":269}
        events=[
            {"league_id":99,"season_id":2065,"home_team_id":11,"away_team_id":12},
            {"league_id":99,"season_id":2083,"home_team_id":11,"away_team_id":13},
        ]
        self.assertEqual(memberships(events,leagues)["11"],{269})
        self.assertEqual(memberships(events,leagues)["13"],{269})

    def test_unverified_leagues_not_promoted(self):
        self.assertFalse(memberships(
            [{"league_id":20,"home_team_id":1,"away_team_id":2}],{"99":269}))

    def test_recipient_uniqueness(self):
        self.assertEqual(reciprocal_unique({"a":{1},"b":{1},"c":{2}}),{"c":2})

    def test_ambiguous_team_not_linked(self):
        self.assertEqual(reciprocal_unique({"a":{1,2},"b":{3}}),{"b":3})

    def test_fc_prefix_suffix(self):
        self.assertEqual(alias_key("FC Barcelona"),alias_key("Barcelona FC"))

    def test_cyrillic_transliteration(self):
        self.assertEqual(alias_key("Шахтар"),alias_key("Shakhtar"))

    def test_distinct_teams_remain_distinct(self):
        self.assertNotEqual(alias_key("Arsenal"),alias_key("Arsenal W"))
        self.assertNotEqual(alias_key("Chelsea"),alias_key("Chelsea U21"))
        self.assertNotEqual(alias_key("Barcelona"),alias_key("Barcelona B"))

    def test_extended_club_generic_words(self):
        self.assertEqual(extended_alias_key("Liverpool Football Club"),extended_alias_key("Liverpool FC"))
        self.assertEqual(extended_alias_key("Paris Soccer Club"),extended_alias_key("Paris"))

    def test_extended_alias_preserves_categories_and_places(self):
        self.assertNotEqual(extended_alias_key("Manchester City"),extended_alias_key("Manchester United"))
        self.assertNotEqual(extended_alias_key("Barcelona B"),extended_alias_key("Barcelona"))
        self.assertNotEqual(extended_alias_key("Barcelona Women"),extended_alias_key("Barcelona"))
        self.assertNotEqual(extended_alias_key("Barcelona U19"),extended_alias_key("Barcelona"))

