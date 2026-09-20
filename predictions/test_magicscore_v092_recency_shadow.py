"""Clean pairing, settlement, operational status, and sealed evaluation tests."""

import json
import tempfile
from datetime import datetime, timedelta, timezone as datetime_timezone
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from football.models import Match, Season, Team, Tournament
from predictions.models import MagicscorePredictionSnapshot
from predictions.services.magicscore_v091.constants import MODEL_VERSION as BASELINE_VERSION
from predictions.services.magicscore_v092.predictor import RECENCY_SHADOW_VERSION
from predictions.services.magicscore_v092.recency_shadow import (
    DIAGNOSTIC_KEYS, EXPERIMENT_ID, SHADOW_LABEL, collect_shadow, load_experiment,
    start_experiment, validation_gate,
)
from predictions.services.magicscore_v092.recency_shadow_evaluation import (
    paired_bootstrap, paired_settled_rows,
)


class _FakeState:
    processed_matches = 100

    def build(self, home_id, away_id, as_of):
        return {key: 120.0 if key == "max_days_since_last_match" else 10.0
                for key in DIAGNOSTIC_KEYS}


class _FakeContext:
    feature_state = _FakeState()

    def __init__(self, as_of):
        self.as_of = as_of

    def predict(self, match):
        if self.as_of >= match.start_timestamp:
            raise ValueError("future target")
        return {
            "model_version": RECENCY_SHADOW_VERSION,
            "p_home": 0.6, "p_draw": 0.2, "p_away": 0.2,
            "predicted_outcome": "H", "confidence": 0.6, "high_confidence": False,
            "attack_defense": {"p_home": 0.6, "p_draw": 0.2, "p_away": 0.2,
                               "lambda_home": 1.5, "lambda_away": 1.0},
            "sos_poisson": {"p_home": 0.6, "p_draw": 0.2, "p_away": 0.2,
                            "lambda_home": 1.5, "lambda_away": 1.0},
            "direct": {"p_home": 0.6, "p_draw": 0.2, "p_away": 0.2},
            "metadata": {"feature_cutoff_rule": "kickoff and stats creation < as_of"},
        }


class _FakePredictor:
    contexts = []

    def __init__(self, artifact_dir, candidate="recency_aligned"):
        self.artifact_dir = Path(artifact_dir)
        self.manifest = {
            "fit_cutoff": "2025-01-01T00:00:00+00:00",
            "sha256": {"direct_1x2.joblib": "test"},
            "training_universe": {"target_ids_sha256": "training-ids"},
        }

    def prepare_batch(self, as_of):
        self.contexts.append(as_of)
        return _FakeContext(as_of)


class RecencyShadowTests(TestCase):
    def setUp(self):
        tournament = Tournament.objects.create(name="Research League")
        season = Season.objects.create(tournament=tournament, name="Research Season")
        home = Team.objects.create(name="Home")
        away = Team.objects.create(name="Away")
        self.now = timezone.now()
        self.match = Match.objects.create(
            home_team=home, away_team=away, tournament=tournament, season=season,
            start_timestamp=self.now + timedelta(days=2), status="scheduled")
        self.other_match = Match.objects.create(
            home_team=home, away_team=away, tournament=tournament, season=season,
            start_timestamp=self.now + timedelta(days=3), status="scheduled")
        self.temp = tempfile.TemporaryDirectory()
        self.artifact = Path(self.temp.name) / "artifact"
        self.artifact.mkdir()
        (self.artifact / "manifest.json").write_text(json.dumps({"artifact": "fixed"}))
        self.experiment_file = Path(self.temp.name) / "experiment.json"
        _FakePredictor.contexts = []

    def tearDown(self):
        self.temp.cleanup()

    def baseline(self, match, generated_at):
        return MagicscorePredictionSnapshot.objects.create(
            match=match, model_version=BASELINE_VERSION, snapshot_label="PROSPECTIVE",
            kickoff=match.start_timestamp, generated_at=generated_at,
            data_cutoff=generated_at, artifact_fit_cutoff=datetime(2025, 1, 1,
                tzinfo=datetime_timezone.utc),
            p_home=0.5, p_draw=0.3, p_away=0.2, predicted_outcome="H",
            confidence=0.5, high_confidence=False, hc_threshold=0.745,
            ad_p_home=0.5, ad_p_draw=0.3, ad_p_away=0.2,
            ad_lambda_home=1.5, ad_lambda_away=1.0,
            sos_p_home=0.5, sos_p_draw=0.3, sos_p_away=0.2,
            sos_lambda_home=1.5, sos_lambda_away=1.0,
            direct_p_home=0.5, direct_p_draw=0.3, direct_p_away=0.2,
            metadata={},
        )

    def _start(self):
        return start_experiment(self.experiment_file, _FakePredictor(self.artifact),
                                now=self.now - timedelta(hours=1))

    def test_exact_cutoff_pair_boundary_idempotence_and_settlement(self):
        self._start()
        old = self.baseline(self.other_match, self.now - timedelta(hours=2))
        baseline = self.baseline(self.match, self.now - timedelta(minutes=30))
        before = MagicscorePredictionSnapshot.objects.values().get(pk=baseline.pk)
        with patch("predictions.services.magicscore_v092.recency_shadow.MagicscoreV092Predictor",
                   _FakePredictor):
            preview = collect_shadow(artifact_dir=self.artifact,
                experiment_file=self.experiment_file, now=self.now)
            self.assertEqual(preview["eligible"], 1)
            self.assertEqual(preview["created"], 0)
            first = collect_shadow(artifact_dir=self.artifact,
                experiment_file=self.experiment_file, now=self.now, commit=True)
            second = collect_shadow(artifact_dir=self.artifact,
                experiment_file=self.experiment_file, now=self.now, commit=True)
        self.assertEqual(first["created"], 1)
        self.assertEqual(second["created"], 0)
        self.assertEqual(_FakePredictor.contexts, [baseline.data_cutoff])
        candidate = MagicscorePredictionSnapshot.objects.get(model_version=RECENCY_SHADOW_VERSION)
        self.assertEqual(candidate.snapshot_label, SHADOW_LABEL)
        self.assertEqual(candidate.data_cutoff, baseline.data_cutoff)
        self.assertEqual(candidate.metadata["baseline_snapshot_id"], baseline.pk)
        self.assertEqual(candidate.metadata["experiment_id"], EXPERIMENT_ID)
        self.assertEqual(candidate.metadata["diagnostics"]["max_days_since_last_match"], 120)
        self.assertEqual(MagicscorePredictionSnapshot.objects.values().get(pk=baseline.pk), before)
        self.assertFalse(MagicscorePredictionSnapshot.objects.filter(match_id=old.match_id,
            model_version=RECENCY_SHADOW_VERSION).exists())
        output = StringIO()
        call_command("settle_magicscore_v092_recency_shadow", stdout=output)
        candidate.refresh_from_db()
        self.assertEqual(candidate.settlement_status, "PENDING")
        self.match.status = "finished"
        self.match.home_score = 2
        self.match.away_score = 1
        self.match.save()
        call_command("settle_magicscore_v092_recency_shadow", stdout=output)
        call_command("settle_magicscore_v092_recency_shadow", stdout=output)
        candidate.refresh_from_db()
        baseline.refresh_from_db()
        self.assertEqual(candidate.actual_outcome, "H")
        self.assertEqual(candidate.settlement_status, "SETTLED")
        self.assertEqual(baseline.settlement_status, "PENDING")
        with self.assertRaisesRegex(ValueError, "invalid baseline pair"):
            paired_settled_rows(load_experiment(self.experiment_file,
                                                _FakePredictor(self.artifact)))
        baseline.settled = True
        baseline.settlement_status = "SETTLED"
        baseline.actual_outcome = "H"
        baseline.correct = True
        baseline.home_score = 2
        baseline.away_score = 1
        baseline.settled_at = timezone.now()
        baseline.save(update_fields=("settled", "settlement_status", "actual_outcome",
                                     "correct", "home_score", "away_score", "settled_at"))
        pairs = paired_settled_rows(load_experiment(self.experiment_file,
                                                   _FakePredictor(self.artifact)))
        self.assertEqual([(b.pk, c.pk) for b, c in pairs], [(baseline.pk, candidate.pk)])
        self.assertEqual(paired_bootstrap(pairs, replicates=20),
                         paired_bootstrap(pairs, replicates=20))
        with patch("predictions.services.magicscore_v092.recency_shadow_evaluation.MagicscoreV092Predictor",
                   _FakePredictor):
            evaluation_output = StringIO()
            call_command("evaluate_magicscore_v092_recency_shadow",
                         artifact_dir=str(self.artifact),
                         experiment_file=str(self.experiment_file),
                         output_json=str(Path(self.temp.name) / "final.json"),
                         stdout=evaluation_output)
        self.assertIn("Settled paired: 1 / 1000", evaluation_output.getvalue())
        self.assertIn("Stale >90d: 1 / 75", evaluation_output.getvalue())
        self.assertIn("No performance metrics emitted", evaluation_output.getvalue())
        self.assertFalse((Path(self.temp.name) / "final.json").exists())
        with patch("predictions.services.magicscore_v092.recency_shadow.MagicscoreV092Predictor",
                   _FakePredictor):
            output = StringIO()
            call_command("magicscore_v092_recency_shadow_status",
                         artifact_dir=str(self.artifact),
                         experiment_file=str(self.experiment_file), stdout=output)
        status = output.getvalue().lower()
        self.assertIn("settled: 1", status)
        for forbidden in ("accuracy", "logloss", "brier", "auc", "wins", "losses", "roi"):
            self.assertNotIn(forbidden, status)

    def test_unstarted_dry_run_and_status_never_expose_performance(self):
        with patch("predictions.services.magicscore_v092.recency_shadow.MagicscoreV092Predictor",
                   _FakePredictor):
            preview = collect_shadow(artifact_dir=self.artifact,
                experiment_file=self.experiment_file, now=self.now)
            self.assertFalse(preview["started"])
            self.assertFalse(self.experiment_file.exists())
            output = StringIO()
            call_command("magicscore_v092_recency_shadow_status",
                         artifact_dir=str(self.artifact),
                         experiment_file=str(self.experiment_file), stdout=output)
        status = output.getvalue().lower()
        self.assertIn("not started", status)
        for forbidden in ("accuracy", "logloss", "brier", "auc", "wins", "losses", "roi"):
            self.assertNotIn(forbidden, status)

    def test_gate_refuses_metrics_before_both_thresholds(self):
        self.assertFalse(validation_gate([])["reached"])
        fake = type("Row", (), {"metadata": {"diagnostics": {
            "max_days_since_last_match": 120}}})()
        self.assertFalse(validation_gate([fake] * 999)["reached"])
        fresh = type("Row", (), {"metadata": {"diagnostics": {
            "max_days_since_last_match": 10}}})()
        self.assertFalse(validation_gate([fake] * 74 + [fresh] * 926)["reached"])
        self.assertTrue(validation_gate([fake] * 75 + [fresh] * 925)["reached"])
        with patch("predictions.services.magicscore_v092.recency_shadow_evaluation.MagicscoreV092Predictor",
                   _FakePredictor):
            output = StringIO()
            call_command("evaluate_magicscore_v092_recency_shadow",
                         artifact_dir=str(self.artifact),
                         experiment_file=str(self.experiment_file), stdout=output)
        self.assertIn("No performance metrics emitted", output.getvalue())
        self.assertFalse((Path(self.temp.name) / "final.json").exists())

    def test_manifest_change_invalidates_persisted_experiment(self):
        first = self._start()
        second = start_experiment(self.experiment_file, _FakePredictor(self.artifact),
                                  now=self.now + timedelta(days=1))
        self.assertEqual(first["experiment_started_at"], second["experiment_started_at"])
        (self.artifact / "manifest.json").write_text(json.dumps({"artifact": "changed"}))
        with self.assertRaisesRegex(ValueError, "artifact_manifest_sha256"):
            load_experiment(self.experiment_file, _FakePredictor(self.artifact))
