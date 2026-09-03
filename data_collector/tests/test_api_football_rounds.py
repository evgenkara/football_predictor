from datetime import timedelta
import sys
import types
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from football.models import Match, Season, Team, Tournament


# This test exercises the collector's persistence path without installing or
# invoking its HTTP dependencies. No provider client is constructed.
requests_stub = types.ModuleType("requests")
dotenv_stub = types.ModuleType("dotenv")
dotenv_stub.load_dotenv = lambda *args, **kwargs: False

with patch.dict(
    sys.modules,
    {
        "requests": requests_stub,
        "dotenv": dotenv_stub,
    },
):
    from data_collector.api_football.global_collector import (
        GlobalApiFootballCollector,
    )


class ApiFootballRoundNormalizationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.tournament = Tournament.objects.create(name="Test League")
        cls.season = Season.objects.create(
            tournament=cls.tournament,
            name="2026/27",
        )
        cls.home_team = Team.objects.create(name="Home")
        cls.away_team = Team.objects.create(name="Away")

    def setUp(self):
        self.collector = GlobalApiFootballCollector.__new__(
            GlobalApiFootballCollector
        )
        self.collector.matches_created = 0
        self.collector.matches_existing = 0

    def fixture_row(self, *, fixture_id, round_label):
        return {
            "fixture": {
                "id": fixture_id,
                "date": timezone.now().isoformat(),
                "status": {"short": "NS"},
            },
            "league": {
                "id": 100,
                "name": "Test League",
                "season": 2026,
                "round": round_label,
            },
            "teams": {
                "home": {"id": 1, "name": "Home"},
                "away": {"id": 2, "name": "Away"},
            },
            "goals": {"home": None, "away": None},
        }

    def upsert(self, row):
        with (
            patch.object(
                self.collector,
                "_get_or_create_team",
                side_effect=(self.home_team, self.away_team),
            ),
            patch.object(
                self.collector,
                "_get_or_create_tournament",
                return_value=self.tournament,
            ),
            patch.object(
                self.collector,
                "_get_or_create_season",
                return_value=self.season,
            ),
        ):
            return self.collector._upsert_fixture(row)

    def test_create_populates_safe_round_number(self):
        fixture_id = self.upsert(
            self.fixture_row(
                fixture_id=7001,
                round_label="Regular Season - 7",
            )
        )

        match = Match.objects.get(external_ids__external_id=fixture_id)

        self.assertEqual(match.round_number, 7)

    def test_refresh_sets_ambiguous_round_to_null(self):
        row = self.fixture_row(
            fixture_id=7002,
            round_label="Round 5",
        )
        fixture_id = self.upsert(row)

        row["league"]["round"] = "Group A - 3"
        self.upsert(row)

        match = Match.objects.get(external_ids__external_id=fixture_id)

        self.assertIsNone(match.round_number)

    def test_refresh_retains_safe_round_when_kickoff_changes(self):
        row = self.fixture_row(
            fixture_id=7003,
            round_label="Regular Season - 38",
        )
        fixture_id = self.upsert(row)

        changed_kickoff = timezone.now() + timedelta(days=7)
        row["fixture"]["date"] = changed_kickoff.isoformat()
        self.upsert(row)

        match = Match.objects.get(external_ids__external_id=fixture_id)

        self.assertEqual(match.round_number, 38)
        self.assertEqual(match.start_timestamp, changed_kickoff)
