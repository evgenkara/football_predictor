import importlib

from django.db import migrations
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from football.models import Match, Season, Team, Tournament
from football.services.rounds import normalize_round_number


class RoundNumberNormalizationTests(SimpleTestCase):
    databases = set()

    def test_accepted_simple_league_shapes(self):
        examples = {
            "Regular Season - 1": 1,
            "Regular Season - 7": 7,
            "Regular Season - 38": 38,
            "Round 5": 5,
        }

        for label, expected in examples.items():
            with self.subTest(label=label):
                self.assertEqual(normalize_round_number(label), expected)

    def test_rejected_or_ambiguous_shapes(self):
        examples = (
            None,
            "",
            "Final",
            "Semi-finals",
            "Quarter-finals",
            "Playoffs",
            "Group A - 3",
            "Championship Round",
            "unknown",
            "Knockout Stage",
            "Regular Season - 0",
            "Regular Season - -1",
            "Round 0",
            "Round -5",
            "Round 5 extra",
            "Stage 2 - Round 5",
            7,
            -1,
            {},
        )

        for label in examples:
            with self.subTest(label=label):
                self.assertIsNone(normalize_round_number(label))

    def test_malformed_large_value_is_safe(self):
        label = "Round " + ("9" * 5000)

        self.assertIsNone(normalize_round_number(label))

    def test_repeated_parsing_is_deterministic(self):
        labels = (
            "Regular Season - 7",
            "Round 5",
            "Group A - 3",
            None,
        )

        first = [normalize_round_number(label) for label in labels]
        second = [normalize_round_number(label) for label in labels]

        self.assertEqual(first, second)


class MatchRoundNumberModelTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.tournament = Tournament.objects.create(name="Test League")
        cls.other_tournament = Tournament.objects.create(name="Other League")
        cls.season = Season.objects.create(
            tournament=cls.tournament,
            name="2026/27",
        )
        cls.other_season = Season.objects.create(
            tournament=cls.other_tournament,
            name="2026/27",
        )
        cls.home_team = Team.objects.create(name="Home")
        cls.away_team = Team.objects.create(name="Away")

    def create_match(self, *, tournament=None, season=None, round_number=None):
        return Match.objects.create(
            home_team=self.home_team,
            away_team=self.away_team,
            tournament=tournament or self.tournament,
            season=season or self.season,
            start_timestamp=timezone.now(),
            status="scheduled",
            round_number=round_number,
        )

    def test_round_number_allows_null(self):
        field = Match._meta.get_field("round_number")
        match = self.create_match()

        match.refresh_from_db()

        self.assertTrue(field.null)
        self.assertTrue(field.blank)
        self.assertIsNone(match.round_number)

    def test_positive_round_number_is_persisted(self):
        match = self.create_match(round_number=7)

        match.refresh_from_db()

        self.assertEqual(match.round_number, 7)

    def test_round_query_is_scoped_by_tournament_and_season(self):
        expected = self.create_match(round_number=7)
        self.create_match(round_number=8)
        self.create_match(
            tournament=self.other_tournament,
            season=self.other_season,
            round_number=7,
        )

        matches = Match.objects.filter(
            tournament=self.tournament,
            season=self.season,
            round_number=7,
        )

        self.assertQuerySetEqual(matches, [expected], ordered=False)

    def test_composite_round_index_exists_in_model_metadata(self):
        index_fields = {
            tuple(index.fields)
            for index in Match._meta.indexes
        }

        self.assertIn(
            ("tournament", "season", "round_number"),
            index_fields,
        )

    def test_authorized_migration_contains_field_and_index(self):
        migration_module = importlib.import_module(
            "football.migrations.0008_match_round_number_and_more"
        )
        operations = migration_module.Migration.operations

        added_fields = {
            (operation.model_name, operation.name)
            for operation in operations
            if isinstance(operation, migrations.AddField)
        }
        added_indexes = {
            (operation.model_name, tuple(operation.index.fields))
            for operation in operations
            if isinstance(operation, migrations.AddIndex)
        }

        self.assertEqual(added_fields, {("match", "round_number")})
        self.assertEqual(
            added_indexes,
            {("match", ("tournament", "season", "round_number"))},
        )
