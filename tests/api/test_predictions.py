from copy import deepcopy
from datetime import datetime, timedelta, timezone
from unittest import mock

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from football.models import Match, Season, Team, Tournament
from football.services.poisson import PoissonPredictor
from predictions.models import (
    ApiFootballPredictionSnapshot,
    PredictionPublication,
    PredictionSnapshot,
    ProspectiveBet,
)
from predictions.services.snapshots import (
    MARKETS_SCHEMA_V1,
    create_prediction_snapshot,
    publish_prediction_snapshot,
)


class MatchPredictionApiTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.home = Team.objects.create(name="Synthetic Prediction Home")
        cls.away = Team.objects.create(name="Synthetic Prediction Away")
        cls.tournament = Tournament.objects.create(name="Synthetic Prediction League")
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

    def prediction_url(self, match=None):
        return reverse("api:v1:match-predictions", args=[(match or self.match).id])

    def snapshot_fields(self, **overrides):
        fields = {
            "match": self.match,
            "model_run_key": "magicscore:api-test:1.0:features=test.v1",
            "model_name": "private-test-model",
            "model_version": "private-model-version",
            "feature_version": "private-feature-version",
            "calibration_version": "private-calibration-version",
            "generated_at": datetime(2026, 9, 1, 10, 30, tzinfo=timezone.utc),
            "data_cutoff_at": datetime(2026, 9, 1, 10, 0, tzinfo=timezone.utc),
            "training_cutoff_at": datetime(2026, 8, 1, 0, 0, tzinfo=timezone.utc),
            "training_dataset_id": "private-training-dataset",
            "code_revision": "private-code-revision",
            "artifact_version": "private-artifact-version",
            "artifact_hash": "a" * 64,
            "markets_schema_version": MARKETS_SCHEMA_V1,
            "markets": {
                "match_result": {"home": 0.52, "draw": 0.27, "away": 0.21},
            },
        }
        fields.update(overrides)
        return fields

    def create_snapshot(self, *, publish=False, **overrides):
        return create_prediction_snapshot(
            publish=publish,
            **self.snapshot_fields(**overrides),
        )

    def test_known_match_without_snapshot_is_unavailable(self):
        response = self.client.get(self.prediction_url())

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {"match_id": self.match.id, "available": False, "prediction": None},
        )

    def test_unpublished_snapshot_is_unavailable(self):
        self.create_snapshot()

        response = self.client.get(self.prediction_url())

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {"match_id": self.match.id, "available": False, "prediction": None},
        )

    def test_published_snapshot_exposes_complete_public_contract(self):
        markets = {
            "match_result": {"home": 0.52, "draw": 0.27, "away": 0.21},
            "total_goals": {"2.5": {"over": 0.61, "under": 0.39}},
            "both_teams_to_score": {"yes": 0.56, "no": 0.44},
            "team_totals": {
                "home": {"1.5": {"over": 0.47, "under": 0.53}},
                "away": {"0.5": {"over": 0.68, "under": 0.32}},
            },
        }
        snapshot = self.create_snapshot(publish=True, markets=markets)

        response = self.client.get(self.prediction_url())

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "match_id": self.match.id,
                "available": True,
                "generated_at": "2026-09-01T10:30:00Z",
                "prediction": {
                    "version": "predictions.v1",
                    "markets": markets,
                },
            },
        )
        self.assertEqual(
            response.json()["prediction"]["markets"]["match_result"]["home"],
            0.52,
        )
        self.assertLessEqual(
            response.json()["prediction"]["markets"]["total_goals"]["2.5"]["over"],
            1.0,
        )
        snapshot.refresh_from_db()
        self.assertEqual(snapshot.markets, markets)

    def test_partial_market_coverage_remains_partial(self):
        markets = {"total_goals": {"1.5": {"over": 0.7, "under": 0.3}}}
        self.create_snapshot(publish=True, markets=markets)

        payload = self.client.get(self.prediction_url()).json()

        self.assertEqual(payload["prediction"]["markets"], markets)
        self.assertNotIn("match_result", payload["prediction"]["markets"])
        self.assertNotIn("both_teams_to_score", payload["prediction"]["markets"])
        self.assertNotIn("team_totals", payload["prediction"]["markets"])

    def test_publication_selects_current_snapshot_and_preserves_history(self):
        old_markets = {"match_result": {"home": 0.4, "draw": 0.3, "away": 0.3}}
        old_snapshot = self.create_snapshot(markets=old_markets)
        replacement_markets = {
            "both_teams_to_score": {"yes": 0.62, "no": 0.38}
        }
        replacement = self.create_snapshot(
            model_run_key="magicscore:api-test:2.0:features=test.v1",
            generated_at=datetime(2026, 9, 1, 12, 30, tzinfo=timezone.utc),
            data_cutoff_at=datetime(2026, 9, 1, 12, 0, tzinfo=timezone.utc),
            markets=replacement_markets,
        )

        publish_prediction_snapshot(old_snapshot)
        self.assertEqual(
            self.client.get(self.prediction_url()).json()["prediction"]["markets"],
            old_markets,
        )
        publish_prediction_snapshot(replacement)

        payload = self.client.get(self.prediction_url()).json()
        self.assertEqual(payload["prediction"]["markets"], replacement_markets)
        self.assertEqual(payload["generated_at"], "2026-09-01T12:30:00Z")
        self.assertEqual(
            PredictionPublication.objects.get(match=self.match).snapshot,
            replacement,
        )
        self.assertEqual(PredictionSnapshot.objects.filter(match=self.match).count(), 2)
        old_snapshot.refresh_from_db()
        self.assertEqual(old_snapshot.markets, old_markets)

    def test_provider_prediction_never_becomes_available_or_leaks(self):
        ApiFootballPredictionSnapshot.objects.create(
            match=self.match,
            fixture_id="private-provider-fixture-id",
            kickoff=self.kickoff,
            hours_to_kickoff=24.0,
            available=True,
            home_probability=0.91,
            draw_probability=0.05,
            away_probability=0.04,
            winner_name="Private Provider Winner",
            winner_comment="Private provider advice",
            under_over="Private provider total",
        )

        payload = self.client.get(self.prediction_url()).json()

        self.assertEqual(
            payload,
            {"match_id": self.match.id, "available": False, "prediction": None},
        )
        serialized = str(payload).lower()
        for private_value in ("provider", "fixture", "winner", "advice", "raw_data"):
            self.assertNotIn(private_value, serialized)

    def test_betting_record_never_becomes_available_or_leaks(self):
        ProspectiveBet.objects.create(
            match=self.match,
            kickoff=self.kickoff,
            target_decision_time=self.kickoff - timedelta(minutes=15),
            model_probability=0.83,
            over_odds=2.1,
            edge=0.12,
            expected_value=0.19,
            decision=ProspectiveBet.Decision.BET,
            reason="Private betting reason",
        )

        payload = self.client.get(self.prediction_url()).json()

        self.assertEqual(
            payload,
            {"match_id": self.match.id, "available": False, "prediction": None},
        )
        serialized = str(payload).lower()
        for private_name in ("bookmaker", "odds", "edge", "expected_value", "decision", "reason"):
            self.assertNotIn(private_name, serialized)

    def test_internal_metadata_and_confidence_are_not_exposed(self):
        self.create_snapshot(publish=True)

        payload = self.client.get(self.prediction_url()).json()
        serialized = str(payload).lower()

        for private_name in (
            "model_run_key",
            "model_name",
            "model_version",
            "feature_version",
            "calibration_version",
            "code_revision",
            "artifact_version",
            "artifact_hash",
            "training_dataset_id",
            "training_cutoff_at",
            "data_cutoff_at",
            "created_at",
            "markets_schema_version",
            "confidence",
            "raw_data",
        ):
            self.assertNotIn(private_name, serialized)

    def test_get_does_not_execute_inference_or_write(self):
        markets = deepcopy(self.snapshot_fields()["markets"])
        snapshot = self.create_snapshot(publish=True, markets=markets)

        with (
            mock.patch.object(
                PoissonPredictor,
                "predict",
                side_effect=AssertionError("Poisson inference must not run"),
            ),
            mock.patch(
                "predictions.services.snapshots.create_prediction_snapshot",
                side_effect=AssertionError("GET must not create a snapshot"),
            ),
            mock.patch(
                "predictions.services.snapshots.publish_prediction_snapshot",
                side_effect=AssertionError("GET must not publish a snapshot"),
            ),
            CaptureQueriesContext(connection) as queries,
        ):
            response = self.client.get(self.prediction_url())

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["prediction"]["markets"], markets)
        write_prefixes = ("INSERT", "UPDATE", "DELETE", "REPLACE")
        self.assertFalse(
            any(query["sql"].lstrip().upper().startswith(write_prefixes) for query in queries)
        )
        snapshot.refresh_from_db()
        self.assertEqual(snapshot.markets, markets)

    def test_unknown_match_is_404_and_endpoint_is_get_only(self):
        self.assertEqual(
            self.client.get("/api/v1/matches/999999999/predictions/").status_code,
            404,
        )
        url = self.prediction_url()
        for method in (self.client.post, self.client.put, self.client.patch, self.client.delete):
            with self.subTest(method=method.__name__):
                self.assertEqual(method(url, {}).status_code, 405)

    def test_route_and_existing_api_endpoints_regress(self):
        self.assertEqual(
            self.prediction_url(),
            f"/api/v1/matches/{self.match.id}/predictions/",
        )
        for path in (
            "/api/v1/",
            "/api/v1/health/",
            "/api/v1/teams/",
            "/api/v1/tournaments/",
            "/api/v1/seasons/",
            "/api/v1/matches/",
            f"/api/v1/matches/{self.match.id}/",
            f"/api/v1/matches/{self.match.id}/statistics/",
        ):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 200)
