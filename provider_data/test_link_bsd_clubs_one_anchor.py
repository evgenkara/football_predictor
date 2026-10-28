from datetime import datetime,timezone,timedelta
from django.test import SimpleTestCase
from provider_data.management.commands.link_bsd_clubs_one_anchor import (
    assignments,unique_anchor_fixture,
)

D=datetime(2026,10,28,15,tzinfo=timezone.utc)

class OneAnchorClubTests(SimpleTestCase):
    def test_fixture_requires_same_finished_score(self):
        self.assertEqual(unique_anchor_fixture(
            {"when":D,"score":(2,1)},[(1,D,2,1,33)]),(1,33))
        self.assertIsNone(unique_anchor_fixture(
            {"when":D,"score":(2,1)},[(1,D,1,2,33)]))

    def test_two_different_verified_opponents_prove_one_team(self):
        proofs={"bsd":{33:{(1,10),(2,20)}}}
        self.assertEqual(assignments(proofs,{}, {33}),{"bsd":33})

    def test_one_opponent_repeated_is_insufficient(self):
        self.assertEqual(assignments({"bsd":{33:{(1,10),(2,10)}}},{},{33}),{})

    def test_conflicting_target_is_rejected(self):
        self.assertEqual(assignments({"bsd":{33:{(1,10),(2,20)},44:{(3,30),(4,40)}}},{},{33,44}),{})

    def test_reverse_collision_rejected(self):
        self.assertEqual(assignments({
            "one":{33:{(1,10),(2,20)}},"two":{33:{(3,30),(4,40)}}
        },{},{33}),{})

    def test_timezone_shift_within_two_hours(self):
        self.assertEqual(unique_anchor_fixture(
            {"when":D,"score":(2,1)},
            [(7,D+timedelta(minutes=90),2,1,33)]),(7,33))

    def test_outside_two_hours_is_not_verified(self):
        self.assertIsNone(unique_anchor_fixture(
            {"when":D,"score":(2,1)},
            [(7,D+timedelta(hours=3),2,1,33)]))

    def test_two_candidate_matches_cannot_prove_identity(self):
        self.assertIsNone(unique_anchor_fixture(
            {"when":D,"score":(2,1)},
            [(7,D+timedelta(minutes=45),2,1,33),
             (8,D+timedelta(minutes=60),2,1,33)]))
