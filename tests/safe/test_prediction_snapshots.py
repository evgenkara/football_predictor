from copy import deepcopy
from datetime import datetime, timedelta, timezone

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase

from football.models import Match, Season, Team, Tournament
from predictions.models import (
    ApiFootballPredictionSnapshot,
    PredictionPublication,
    PredictionSnapshot,
    ProspectiveBet,
)
from predictions.services.snapshots import (
    MARKETS_SCHEMA_V1,
    create_prediction_snapshot,
    get_official_prediction_snapshot,
    publish_prediction_snapshot,
)


class PredictionSnapshotTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.home = Team.objects.create(name="Synthetic Home")
        cls.away = Team.objects.create(name="Synthetic Away")
        cls.tournament = Tournament.objects.create(name="Synthetic League")
        cls.season = Season.objects.create(
            tournament=cls.tournament,
            name="2026/27",
        )
        cls.kickoff = datetime(2026, 9, 2, 18, 0, tzinfo=timezone.utc)
        cls.match = Match.objects.create(
            home_team=cls.home,
            away_team=cls.away,
            tournament=cls.tournament,
            season=cls.season,
            start_timestamp=cls.kickoff,
            status="notstarted",
        )

    def snapshot_fields(self, **overrides):
        fields = {
            "match": self.match,
            "model_run_key": "magicscore:test_family:1.0:features=test.v1",
            "model_name": "test_family",
            "model_version": "1.0",
            "feature_version": "test.v1",
            "calibration_version": None,
            "generated_at": self.kickoff - timedelta(hours=6),
            "data_cutoff_at": self.kickoff - timedelta(hours=7),
            "training_cutoff_at": None,
            "training_dataset_id": "",
            "code_revision": "test-revision",
            "artifact_version": "",
            "artifact_hash": "",
            "markets_schema_version": MARKETS_SCHEMA_V1,
            "markets": {
                "match_result": {
                    "home": 0.51,
                    "draw": 0.27,
                    "away": 0.22,
                }
            },
        }
        fields.update(overrides)
        return fields

    def create_snapshot(self, **overrides):
        return create_prediction_snapshot(**self.snapshot_fields(**overrides))

    def assert_markets_rejected(self, markets):
        with self.assertRaises(ValidationError):
            self.create_snapshot(markets=markets)

    def test_valid_snapshot_uses_canonical_match_without_provider_identity(self):
        snapshot = self.create_snapshot()

        self.assertEqual(snapshot.match, self.match)
        self.assertIsNone(self.match.sofascore_id)
        self.assertEqual(self.match.prediction_snapshots.get(), snapshot)
        model_fields = {field.name for field in PredictionSnapshot._meta.get_fields()}
        self.assertFalse(
            model_fields
            & {
                "fixture_id",
                "provider",
                "provider_prediction_id",
                "bookmaker",
                "odds",
                "edge",
                "expected_value",
                "decision",
                "stake",
                "profit",
                "confidence",
                "raw_data",
            }
        )

    def test_explicit_identity_fields_are_required(self):
        for field_name in (
            "model_run_key",
            "model_name",
            "model_version",
            "feature_version",
            "code_revision",
            "markets_schema_version",
        ):
            with self.subTest(field_name=field_name), self.assertRaises(ValidationError):
                self.create_snapshot(**{field_name: ""})

        with self.assertRaises(ValidationError):
            self.create_snapshot(calibration_version="")

    def test_valid_complete_and_partial_markets_are_accepted(self):
        complete = self.create_snapshot(
            markets={
                "match_result": {"home": 0.5, "draw": 0.25, "away": 0.25},
                "total_goals": {"2.5": {"over": 0.58, "under": 0.42}},
                "both_teams_to_score": {"yes": 0.55, "no": 0.45},
                "team_totals": {
                    "home": {"1.5": {"over": 0.4, "under": 0.6}}
                },
            }
        )
        partial = self.create_snapshot(
            model_run_key="magicscore:test_family:1.1:features=test.v1",
            markets={"total_goals": {"2.5": {"over": 0.58, "under": 0.42}}},
        )

        self.assertIn("both_teams_to_score", complete.markets)
        self.assertNotIn("match_result", partial.markets)

    def test_probability_below_zero_is_rejected(self):
        self.assert_markets_rejected(
            {"match_result": {"home": -0.01, "draw": 0.4, "away": 0.61}}
        )

    def test_probability_above_one_is_rejected(self):
        self.assert_markets_rejected(
            {"match_result": {"home": 1.01, "draw": 0.0, "away": -0.01}}
        )

    def test_nan_infinity_and_boolean_are_rejected(self):
        for invalid in (float("nan"), float("inf"), float("-inf"), True, False):
            with self.subTest(invalid=invalid):
                markets = {
                    "match_result": {"home": invalid, "draw": 0.4, "away": 0.6}
                }
                self.assert_markets_rejected(markets)

    def test_non_normalized_groups_are_rejected(self):
        self.assert_markets_rejected(
            {"match_result": {"home": 0.5, "draw": 0.3, "away": 0.3}}
        )
        self.assert_markets_rejected(
            {"total_goals": {"2.5": {"over": 0.6, "under": 0.5}}}
        )

    def test_malformed_namespace_and_market_members_are_rejected(self):
        self.assert_markets_rejected(
            {"match_results": {"home": 0.5, "draw": 0.3, "away": 0.2}}
        )
        self.assert_markets_rejected(
            {"match_result": {"home": 0.6, "away": 0.4}}
        )
        self.assert_markets_rejected(
            {"total_goals": {"02.5": {"over": 0.5, "under": 0.5}}}
        )

    def test_unavailable_market_is_omitted_not_null_or_empty(self):
        snapshot = self.create_snapshot(
            markets={"match_result": {"home": 0.0, "draw": 0.4, "away": 0.6}}
        )
        self.assertNotIn("total_goals", snapshot.markets)
        self.assertEqual(snapshot.markets["match_result"]["home"], 0.0)

        for invalid in (
            {"total_goals": None},
            {"total_goals": {}},
            {},
        ):
            with self.subTest(invalid=invalid):
                self.assert_markets_rejected(invalid)

    def test_generation_and_cutoff_semantics(self):
        with self.assertRaises(ValidationError):
            self.create_snapshot(
                data_cutoff_at=self.kickoff - timedelta(hours=5),
                generated_at=self.kickoff - timedelta(hours=6),
            )
        with self.assertRaises(ValidationError):
            self.create_snapshot(
                training_cutoff_at=self.kickoff - timedelta(hours=4),
            )

        historical = self.create_snapshot(
            generated_at=self.kickoff + timedelta(hours=2),
            data_cutoff_at=self.kickoff + timedelta(hours=1),
        )
        self.assertIsNotNone(historical.pk)
        with self.assertRaises(ValidationError):
            publish_prediction_snapshot(historical)

        with self.assertRaises(ValidationError):
            self.create_snapshot(generated_at=datetime(2026, 9, 2, 12, 0))

    def test_historical_snapshots_coexist_and_default_order_is_deterministic(self):
        older = self.create_snapshot()
        newer = self.create_snapshot(
            data_cutoff_at=self.kickoff - timedelta(hours=5),
            generated_at=self.kickoff - timedelta(hours=4),
        )

        self.assertEqual(list(self.match.prediction_snapshots.all()), [newer, older])

    def test_official_selection_and_replacement_preserve_old_snapshot(self):
        first_markets = deepcopy(self.snapshot_fields()["markets"])
        first = self.create_snapshot(markets=first_markets)
        publish_prediction_snapshot(first)
        self.assertEqual(get_official_prediction_snapshot(self.match), first)

        replacement = self.create_snapshot(
            data_cutoff_at=self.kickoff - timedelta(hours=5),
            generated_at=self.kickoff - timedelta(hours=4),
            markets={"match_result": {"home": 0.52, "draw": 0.26, "away": 0.22}},
        )
        publish_prediction_snapshot(replacement)

        self.assertEqual(get_official_prediction_snapshot(self.match), replacement)
        self.assertEqual(PredictionPublication.objects.filter(match=self.match).count(), 1)
        first.refresh_from_db()
        self.assertEqual(first.markets, first_markets)
        self.assertEqual(self.match.prediction_snapshots.count(), 2)

    def test_duplicate_current_publication_is_rejected_by_database_identity(self):
        first = self.create_snapshot()
        second = self.create_snapshot(
            data_cutoff_at=self.kickoff - timedelta(hours=5),
            generated_at=self.kickoff - timedelta(hours=4),
        )
        publish_prediction_snapshot(first)

        with self.assertRaises((ValidationError, IntegrityError)), transaction.atomic():
            PredictionPublication.objects.create(match=self.match, snapshot=second)
        self.assertEqual(get_official_prediction_snapshot(self.match), first)

    def test_publication_revalidates_the_stored_snapshot(self):
        invalid = PredictionSnapshot(**self.snapshot_fields())
        invalid.markets = {
            "match_result": {"home": 0.9, "draw": 0.2, "away": 0.1}
        }
        PredictionSnapshot.objects.bulk_create([invalid])

        with self.assertRaises(ValidationError):
            publish_prediction_snapshot(invalid)
        self.assertIsNone(get_official_prediction_snapshot(self.match))

    def test_snapshot_save_cannot_overwrite_existing_payload(self):
        snapshot = self.create_snapshot()
        original_markets = deepcopy(snapshot.markets)
        snapshot.markets = {"match_result": {"home": 0.8, "draw": 0.1, "away": 0.1}}

        with self.assertRaises(ValidationError):
            snapshot.save()
        snapshot.refresh_from_db()
        self.assertEqual(snapshot.markets, original_markets)

    def test_provider_and_betting_rows_never_become_official_snapshots(self):
        ApiFootballPredictionSnapshot.objects.create(
            match=self.match,
            fixture_id="provider-only-id",
            kickoff=self.kickoff,
            hours_to_kickoff=24.0,
            available=True,
            home_probability=0.4,
            draw_probability=0.3,
            away_probability=0.3,
        )
        ProspectiveBet.objects.create(
            match=self.match,
            kickoff=self.kickoff,
            target_decision_time=self.kickoff - timedelta(minutes=15),
            decision=ProspectiveBet.Decision.NO_ODDS,
        )

        self.assertIsNone(get_official_prediction_snapshot(self.match))

    def test_create_service_can_publish_atomically(self):
        snapshot = create_prediction_snapshot(
            publish=True,
            **self.snapshot_fields(),
        )
        self.assertEqual(get_official_prediction_snapshot(self.match), snapshot)
