from datetime import datetime, timedelta, timezone
from django.test import SimpleTestCase
from provider_data.management.commands.link_bsd_last_clubs import (
    unique_candidate, strong_links,
)

D=datetime(2026,10,28,12,tzinfo=timezone.utc)

class LastClubsTests(SimpleTestCase):
    def test_single_strong_fixture(self):
        self.assertEqual(unique_candidate(
            {"when":D,"score":(2,1)},[(7,D+timedelta(seconds=80),2,1,30)]),(7,30))

    def test_score_or_time_mismatch(self):
        self.assertIsNone(unique_candidate(
            {"when":D,"score":(2,1)},[(7,D,1,2,30)]))
        self.assertIsNone(unique_candidate(
            {"when":D,"score":(2,1)},[(7,D+timedelta(minutes=3),2,1,30)]))

    def test_ambiguous_fixture_rejected(self):
        self.assertIsNone(unique_candidate(
            {"when":D,"score":(2,1)},[(7,D,2,1,30),(8,D,2,1,31)]))

    def test_reverse_collision_rejected(self):
        proofs={"one":{30:{"m1"}},"two":{30:{"m2"}}}
        self.assertEqual(strong_links(proofs,set(),{30}),{})

    def test_existing_canonical_owner_rejected(self):
        self.assertEqual(strong_links({"one":{30:{"m1"}}},{30},{30}),{})

    def test_contradictory_source_fixtures_rejected(self):
        self.assertEqual(strong_links(
            {"one":{30:{"m1"},31:{"m2"}}},set(),{30,31}),{})
