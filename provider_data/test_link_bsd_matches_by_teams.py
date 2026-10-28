from datetime import datetime, timezone, timedelta
from django.test import SimpleTestCase
from provider_data.management.commands.link_bsd_matches_by_teams import decide_fixture

D=datetime(2026,10,28,15,tzinfo=timezone.utc)

class TeamBasedFixturesTest(SimpleTestCase):
    def test_unique_matching_teams_time_score(self):
        self.assertEqual(decide_fixture(
            {"kickoff":D,"status":"finished","home_score":2,"away_score":1},
            [(42,D,2,1)]),42)

    def test_different_final_score_is_rejected(self):
        self.assertIsNone(decide_fixture(
            {"kickoff":D,"status":"finished","home_score":2,"away_score":1},
            [(42,D,1,2)]))

    def test_distant_kickoff_rejected(self):
        self.assertIsNone(decide_fixture(
            {"kickoff":D},[(42,D+timedelta(hours=3),None,None)]))

    def test_two_fixtures_in_window_ambiguous(self):
        self.assertIsNone(decide_fixture(
            {"kickoff":D},[(42,D,None,None),(43,D+timedelta(minutes=30),None,None)]))

    def test_final_date_only_offset_with_unique_score(self):
        self.assertEqual(decide_fixture(
            {"kickoff":D,"status":"finished","home_score":2,"away_score":1},
            [(42,D+timedelta(hours=18),2,1)]),42)

    def test_extended_offset_requires_final_result(self):
        self.assertIsNone(decide_fixture(
            {"kickoff":D,"status":"notstarted"},
            [(42,D+timedelta(hours=18),None,None)]))

    def test_extended_window_requires_one_result(self):
        self.assertIsNone(decide_fixture(
            {"kickoff":D,"status":"finished","home_score":2,"away_score":1},
            [(42,D+timedelta(hours=18),2,1),
             (43,D+timedelta(hours=24),2,1)]))

    def test_extended_window_rejects_score_mismatch(self):
        self.assertIsNone(decide_fixture(
            {"kickoff":D,"status":"finished","home_score":2,"away_score":1},
            [(42,D+timedelta(hours=18),0,0)]))
