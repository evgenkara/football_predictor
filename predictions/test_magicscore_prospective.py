import json
import tempfile
from datetime import datetime, timedelta, timezone as datetime_timezone
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from football.models import Match, Season, Team, Tournament
from predictions.models import MagicscorePredictionSnapshot
from predictions.services.magicscore_v091.constants import MODEL_VERSION


class FakePredictor:
    result = {
        "model_version": MODEL_VERSION,
        "p_home": 0.8,
        "p_draw": 0.1,
        "p_away": 0.1,
        "predicted_outcome": "H",
        "confidence": 0.8,
        "high_confidence": True,
        "attack_defense": {
            "p_home": 0.6,
            "p_draw": 0.2,
            "p_away": 0.2,
            "lambda_home": 1.7,
            "lambda_away": 0.9,
        },
        "sos_poisson": {
            "p_home": 0.5,
            "p_draw": 0.3,
            "p_away": 0.2,
            "lambda_home": 1.5,
            "lambda_away": 1.0,
        },
        "direct": {"p_home": 0.7, "p_draw": 0.2, "p_away": 0.1},
        "metadata": {
            "fit_cutoff": "2025-01-01T00:00:00+00:00",
            "feature_cutoff_rule": "history strictly before as_of",
            "historical_match_count": 50,
        },
    }

    def __init__(self, artifact_dir):
        self.artifact_dir = Path(artifact_dir).resolve()
        self.manifest = {
            "fit_cutoff": "2025-01-01T00:00:00+00:00",
            "sha256": {"direct_1x2.joblib": "abc"},
        }

    def predict(self, match, as_of):
        return self.result

    def prepare_batch(self, as_of):
        return FakeBatchContext(as_of)


class FakeBatchContext:
    def __init__(self, as_of):
        self.as_of = as_of
        self.feature_state = type("FeatureState", (), {"processed_matches": 50})()

    def predict(self, match):
        result = {
            **FakePredictor.result,
            "metadata": {
                **FakePredictor.result["metadata"],
                "as_of": self.as_of.isoformat(),
                "data_cutoff": self.as_of.isoformat(),
            },
        }
        return result


class MagicscoreProspectiveTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        tournament = Tournament.objects.create(name="Test League")
        season = Season.objects.create(tournament=tournament, name="Test Season")
        home = Team.objects.create(name="Home")
        away = Team.objects.create(name="Away")
        cls.match = Match.objects.create(
            home_team=home,
            away_team=away,
            tournament=tournament,
            season=season,
            start_timestamp=timezone.now() + timedelta(days=2),
            status="scheduled",
        )

    def setUp(self):
        self.artifacts = tempfile.TemporaryDirectory()
        Path(self.artifacts.name, "manifest.json").write_text(json.dumps({"test": True}))

    def tearDown(self):
        self.artifacts.cleanup()

    def snapshot_values(self, **overrides):
        generated_at = timezone.now()
        values = {
            "match": self.match,
            "model_version": MODEL_VERSION,
            "snapshot_label": "PROSPECTIVE",
            "kickoff": self.match.start_timestamp,
            "generated_at": generated_at,
            "data_cutoff": generated_at,
            "artifact_fit_cutoff": datetime(
                2025, 1, 1, tzinfo=datetime_timezone.utc
            ),
            "p_home": 0.8,
            "p_draw": 0.1,
            "p_away": 0.1,
            "predicted_outcome": "H",
            "confidence": 0.8,
            "high_confidence": True,
            "hc_threshold": 0.745,
            "ad_p_home": 0.6,
            "ad_p_draw": 0.2,
            "ad_p_away": 0.2,
            "ad_lambda_home": 1.7,
            "ad_lambda_away": 0.9,
            "sos_p_home": 0.5,
            "sos_p_draw": 0.3,
            "sos_p_away": 0.2,
            "sos_lambda_home": 1.5,
            "sos_lambda_away": 1.0,
            "direct_p_home": 0.7,
            "direct_p_draw": 0.2,
            "direct_p_away": 0.1,
            "metadata": {"audit": True},
        }
        values.update(overrides)
        return values

    def create_snapshot(self, **overrides):
        return MagicscorePredictionSnapshot.objects.create(
            **self.snapshot_values(**overrides)
        )

    def record(self):
        output = StringIO()
        with patch(
            "predictions.management.commands.record_magicscore_v091."
            "MagicscoreV091Predictor",
            FakePredictor,
        ):
            call_command(
                "record_magicscore_v091",
                artifact_dir=self.artifacts.name,
                match_id=self.match.pk,
                stdout=output,
            )
        return output.getvalue()

    def test_snapshot_unique_constraint(self):
        self.create_snapshot()
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.create_snapshot()

    def test_record_creates_strictly_pre_kickoff_snapshot(self):
        self.record()
        snapshot = MagicscorePredictionSnapshot.objects.get()
        self.assertLess(snapshot.generated_at, snapshot.kickoff)
        self.assertLess(snapshot.data_cutoff, snapshot.kickoff)

    def test_second_record_skips_without_modifying_first_snapshot(self):
        self.record()
        before = MagicscorePredictionSnapshot.objects.values().get()
        output = StringIO()
        with patch(
            "predictions.management.commands.record_magicscore_v091."
            "MagicscoreV091Predictor",
            side_effect=AssertionError("existing snapshot must skip artifact loading"),
        ):
            call_command(
                "record_magicscore_v091",
                artifact_dir=self.artifacts.name,
                match_id=self.match.pk,
                stdout=output,
            )
        after = MagicscorePredictionSnapshot.objects.values().get()
        self.assertEqual(after, before)
        self.assertEqual(MagicscorePredictionSnapshot.objects.count(), 1)
        self.assertIn("SKIP_EXISTING", output.getvalue())
        self.assertIn("existing_skipped=1", output.getvalue())
        self.assertIn("predicted=0", output.getvalue())

    def test_prediction_fields_cannot_be_modified(self):
        snapshot = self.create_snapshot()
        snapshot.p_home = 0.7
        with self.assertRaisesMessage(ValidationError, "Prediction fields are immutable"):
            snapshot.save()

    def test_settlement_fields_can_be_modified(self):
        snapshot = self.create_snapshot()
        snapshot.settled = True
        snapshot.settlement_status = snapshot.SettlementStatus.SETTLED
        snapshot.actual_outcome = "H"
        snapshot.correct = True
        snapshot.home_score = 1
        snapshot.away_score = 0
        snapshot.settled_at = timezone.now()
        snapshot.save()
        snapshot.refresh_from_db()
        self.assertTrue(snapshot.settled)
        self.assertTrue(snapshot.correct)

    def test_home_draw_and_away_settlement(self):
        cases = ((2, 1, "H"), (1, 1, "D"), (0, 1, "A"))
        for index, (home_score, away_score, outcome) in enumerate(cases):
            with self.subTest(outcome=outcome):
                match = Match.objects.create(
                    home_team=self.match.home_team,
                    away_team=self.match.away_team,
                    tournament=self.match.tournament,
                    season=self.match.season,
                    start_timestamp=timezone.now() - timedelta(hours=index + 1),
                    status="finished",
                    home_score=home_score,
                    away_score=away_score,
                )
                self.create_snapshot(
                    match=match,
                    kickoff=match.start_timestamp,
                    generated_at=match.start_timestamp - timedelta(hours=1),
                    data_cutoff=match.start_timestamp - timedelta(hours=1),
                    snapshot_label=f"RESULT-{index}",
                    predicted_outcome=outcome,
                )
        call_command("settle_magicscore_v091", stdout=StringIO())
        rows = MagicscorePredictionSnapshot.objects.filter(
            snapshot_label__startswith="RESULT-"
        )
        self.assertEqual(set(rows.values_list("actual_outcome", flat=True)), {"H", "D", "A"})
        self.assertFalse(rows.filter(correct=False).exists())

    def test_incorrect_prediction_settlement(self):
        self.match.status = "finished"
        self.match.home_score = 0
        self.match.away_score = 1
        self.match.save()
        snapshot = self.create_snapshot()
        call_command("settle_magicscore_v091", stdout=StringIO())
        snapshot.refresh_from_db()
        self.assertEqual(snapshot.actual_outcome, "A")
        self.assertFalse(snapshot.correct)

    def test_abnormal_terminal_statuses_are_void(self):
        statuses = ("awarded", "walkover", "abandoned", "cancelled", "canc", "abd")
        for index, status in enumerate(statuses):
            match = Match.objects.create(
                home_team=self.match.home_team,
                away_team=self.match.away_team,
                tournament=self.match.tournament,
                season=self.match.season,
                start_timestamp=timezone.now() - timedelta(days=index + 1),
                status=status,
                home_score=3,
                away_score=0,
            )
            self.create_snapshot(
                match=match,
                kickoff=match.start_timestamp,
                generated_at=match.start_timestamp - timedelta(hours=1),
                data_cutoff=match.start_timestamp - timedelta(hours=1),
                snapshot_label=f"VOID-{index}",
            )
        call_command("settle_magicscore_v091", stdout=StringIO())
        voids = MagicscorePredictionSnapshot.objects.filter(
            snapshot_label__startswith="VOID-"
        )
        self.assertEqual(voids.count(), len(statuses))
        self.assertFalse(voids.exclude(settlement_status="VOID").exists())
        self.assertFalse(voids.exclude(correct=None, actual_outcome="").exists())

    def test_scheduled_match_remains_pending(self):
        snapshot = self.create_snapshot()
        call_command("settle_magicscore_v091", stdout=StringIO())
        snapshot.refresh_from_db()
        self.assertFalse(snapshot.settled)
        self.assertEqual(snapshot.settlement_status, "PENDING")

    def test_high_confidence_and_threshold_are_preserved(self):
        self.record()
        snapshot = MagicscorePredictionSnapshot.objects.get()
        self.assertIs(snapshot.high_confidence, FakePredictor.result["high_confidence"])
        self.assertEqual(snapshot.confidence, FakePredictor.result["confidence"])
        self.assertEqual(snapshot.hc_threshold, 0.745)

    def test_report_excludes_void_from_accuracy_denominator(self):
        self.create_snapshot(
            settled=True,
            settlement_status="SETTLED",
            actual_outcome="H",
            correct=True,
        )
        self.create_snapshot(
            snapshot_label="VOID",
            settled=True,
            settlement_status="VOID",
            correct=None,
        )
        output = StringIO()
        call_command("report_magicscore_v091", stdout=output)
        self.assertIn("overall settled: N=1 accuracy=100.00%", output.getvalue())
        self.assertIn("void: 1", output.getvalue())

    def test_probability_sums_are_validated(self):
        with self.assertRaisesMessage(ValidationError, "probabilities must sum to 1"):
            self.create_snapshot(p_home=0.7)

    def test_generated_at_must_be_before_kickoff(self):
        with self.assertRaisesMessage(
            ValidationError, "generated_at must be strictly before kickoff"
        ):
            self.create_snapshot(generated_at=self.match.start_timestamp)

    def test_record_command_makes_no_external_api_calls(self):
        with patch("requests.sessions.Session.request") as request:
            self.record()
        request.assert_not_called()
