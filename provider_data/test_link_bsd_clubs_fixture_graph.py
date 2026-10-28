from collections import defaultdict
from datetime import datetime, timedelta, timezone
from django.test import SimpleTestCase
from provider_data.management.commands.link_bsd_clubs_fixture_graph import (
    matching_fixture, infer_teams,
)

D=datetime(2026,10,28,12,0,tzinfo=timezone.utc)

def fixture_index(*rows):
    idx=defaultdict(list)
    for match_id,seconds,hs,aws,home,away in rows:
        dt=D+timedelta(seconds=seconds)
        idx[(55,int(dt.timestamp()//60),hs,aws)].append(
            (match_id,dt.timestamp(),home,away))
    return idx

class FixtureGraphTests(SimpleTestCase):
    def test_both_clubs_unknown_unique_fixture(self):
        index=fixture_index((101,55,2,1,10,20))
        self.assertEqual(matching_fixture(55,D,(2,1),index),(101,10,20))

    def test_known_club_contradiction_is_veto(self):
        index=fixture_index((101,0,2,1,10,20))
        self.assertIsNone(matching_fixture(55,D,(2,1),index,known_home=99))

    def test_two_same_kickoff_and_score_are_ambiguous(self):
        index=fixture_index((101,0,2,1,10,20),(102,0,2,1,11,21))
        self.assertIsNone(matching_fixture(55,D,(2,1),index))

    def test_time_and_score_constraints(self):
        index=fixture_index((101,180,2,1,10,20))
        self.assertIsNone(matching_fixture(55,D,(2,1),index))
        self.assertIsNone(matching_fixture(55,D,(0,0),index))

    def test_three_matches_and_two_opponents(self):
        proof={"bsd":{99:{("m1","op1"),("m2","op2"),("m3","op1")}}}
        self.assertEqual(infer_teams(proof,{}, {99}),
            {"bsd":(99,(3,2))})

    def test_one_fixture_or_one_opponent_not_enough(self):
        proof={"bsd":{99:{("m1","op1"),("m2","op1"),("m3","op1")}}}
        self.assertEqual(infer_teams(proof,{}, {99}),{})
        proof={"bsd":{99:{("m1","op1"),("m2","op2")}}}
        self.assertEqual(infer_teams(proof,{}, {99}),{})

    def test_conflicting_targets_veto(self):
        proof={"bsd":{
            99:{("m1","op1"),("m2","op2"),("m3","op1")},
            88:{("m4","op1"),("m5","op2"),("m6","op1")},
        }}
        self.assertEqual(infer_teams(proof,{}, {99,88}),{})

    def test_reverse_identity_conflict_veto(self):
        events={("m1","op1"),("m2","op2"),("m3","op1")}
        proof={"bsd1":{99:events},"bsd2":{99:events}}
        self.assertEqual(infer_teams(proof,{}, {99}),{})
        self.assertEqual(infer_teams({"bsd1":{99:events}},{"fixed":99},{99}),{})
