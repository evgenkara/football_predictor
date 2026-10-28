from datetime import datetime, timedelta, timezone
from django.test import SimpleTestCase
from provider_data.management.commands.link_bsd_clubs_multi_fixture import (
    unique_anchor_fixture, assignments,
)

D=datetime(2026,10,28,12,tzinfo=timezone.utc)

class MultiFixtureTests(SimpleTestCase):
    def test_24_hour_drift_unique(self):
        self.assertEqual(unique_anchor_fixture(
            {"when":D,"score":(2,1)},
            [(77,D+timedelta(hours=16),2,1,42)]),(77,42))

    def test_ambiguous_date_drift_veto(self):
        self.assertIsNone(unique_anchor_fixture(
            {"when":D,"score":(2,1)},
            [(77,D,2,1,42),(78,D+timedelta(hours=16),2,1,42)]))

    def test_requires_three_fixtures_two_distinct_anchors(self):
        self.assertEqual(assignments({"bsd":{"api":{(11,1),(12,2),(13,1)}}},
            {},{"api"}),{"bsd":"api"})
        self.assertEqual(assignments({"bsd":{"api":{(11,1),(12,2)}}},
            {},{"api"}),{})

    def test_conflicting_api_targets_veto(self):
        self.assertEqual(assignments({"bsd":{
            "api":{(11,1),(12,2),(13,1)},
            "other":{(14,1),(15,2),(16,1)}}},
            {},{"api","other"}),{})
