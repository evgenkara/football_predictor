from django.test import SimpleTestCase
from provider_data.management.commands.link_bsd_clubs_all_seasons import (
    memberships, reciprocal_unique,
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
