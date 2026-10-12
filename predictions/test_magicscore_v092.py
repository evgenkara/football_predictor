"""Time-awareness, leakage, missing-data, and artifact contract tests."""

import json
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from django.test import SimpleTestCase

from predictions.services.magicscore_v092.attack_defense import AttackDefenseState
from predictions.services.magicscore_v092.benchmark import summarize
from predictions.services.magicscore_v092.elo import EloTracker
from predictions.services.magicscore_v092.features import (
    FeatureState, DIRECT_FEATURES, SOS_FEATURES, build_training_samples, feature_vector,
)
from predictions.services.magicscore_v092.predictor import MagicscoreV092Predictor
from predictions.services.magicscore_v092.constants import RAW_METRICS, frozen_constants
from predictions.services.magicscore_v092.training import fit_and_save


BASE = datetime(2026, 1, 1, tzinfo=timezone.utc)


def statistics(day, home=1, away=2, home_goals=2, away_goals=1, value=10):
    match = SimpleNamespace(
        id=day + 100, home_team_id=home, away_team_id=away, tournament_id=1,
        season_id=2026, start_timestamp=BASE + timedelta(days=day),
        home_score=home_goals, away_score=away_goals,
    )
    fields = {f"{side}_{metric}": value for side in ("home", "away") for metric in RAW_METRICS}
    return SimpleNamespace(match=match, match_id=match.id, **fields)


class TimeAwareStateTests(SimpleTestCase):
    def test_benchmark_metrics_and_groups_are_paired_and_finite(self):
        rows = [
            {"actual": "H", "probabilities": (0.7, 0.2, 0.1), "recency": 5, "coverage": 0.0},
            {"actual": "D", "probabilities": (0.4, 0.3, 0.3), "recency": 45, "coverage": 0.5},
            {"actual": "A", "probabilities": (0.1, 0.2, 0.7), "recency": 120, "coverage": 1.0},
        ]
        report = summarize(rows)
        self.assertEqual(report["n"], 3)
        self.assertAlmostEqual(report["accuracy"], 2 / 3)
        self.assertEqual(report["recency_broad"][">90d"]["n"], 1)
        self.assertEqual(report["raw_coverage_bands"]["0%"]["n"], 1)
        self.assertTrue(np.isfinite(report["draw_auc"]))

    def test_elo_half_life_and_pre_match_update(self):
        elo = EloTracker(half_life=180)
        elo.ratings[1] = 1700
        elo.last_seen[1] = BASE
        elo.matches_played[1] = 10
        self.assertAlmostEqual(elo.rating(1, BASE), 1700)
        self.assertAlmostEqual(elo.rating(1, BASE + timedelta(days=180)), 1600)
        self.assertLess(abs(elo.rating(1, BASE + timedelta(days=1800)) - 1500), 1)
        match = statistics(180).match
        old = elo.rating(1, match.start_timestamp)
        expected = elo.expected_home(1, 2, match.start_timestamp)
        elo.update(match)
        self.assertAlmostEqual(elo.ratings[1], old + 20 * (1 - expected))
        self.assertEqual(elo.match_count(1), 11)
        with self.assertRaises(ValueError):
            elo.rating(1, BASE)

    def test_attack_defense_half_life_and_pre_match_update(self):
        state = AttackDefenseState(half_life=180)
        state.attack[1] = 1.0
        state.defense[1] = -0.4
        state.last_seen[1] = BASE
        attack, defense = state.effective(1, BASE + timedelta(days=180))
        self.assertAlmostEqual(attack, 0.5)
        self.assertAlmostEqual(defense, -0.2)
        before_lambda = state.expected_goals(1, 2, 1, BASE + timedelta(days=180))[0]
        state.update(1, 2, 1, 2, 1, BASE + timedelta(days=180))
        self.assertAlmostEqual(state.attack[1], state._clip(0.995 * 0.5 + 0.035 * (2 - before_lambda)))
        self.assertEqual(state.last_seen[1], BASE + timedelta(days=180))

    def test_recency_coverage_and_decay(self):
        state = FeatureState(form_half_life=30)
        for day, goals in ((0, 4), (20, 3), (40, 2), (60, 1), (100, 0)):
            state.update(statistics(day, home_goals=goals, value=None))
        target = BASE + timedelta(days=110)
        values = state.build(1, 2, target)
        self.assertEqual(values["home_days_since_last_match"], 10)
        self.assertEqual(values["home_mean_age_last5_days"], 66)
        self.assertEqual(values["home_oldest_age_last5_days"], 110)
        self.assertEqual(values["home_history_span_last5_days"], 100)
        self.assertEqual([values[f"home_matches_last_{n}d"] for n in (30, 60, 90)], [1, 2, 4])
        self.assertEqual(values["home_raw_value_coverage"], 0)
        self.assertEqual(values["home_raw_metric_dimension_coverage"], 0)
        self.assertEqual(values["home_missing_metric_fraction"], 1)
        self.assertTrue(np.isnan(values["home_shots_for_decay"]))
        self.assertTrue(np.isnan(feature_vector(values, DIRECT_FEATURES)[0, DIRECT_FEATURES.index("home_shots_for_decay")]))
        self.assertGreater(values["home_goals_for"], values["home_goals_for_decay"])
        self.assertEqual(values["home_elo_matches"], 5)
        self.assertTrue(set(DIRECT_FEATURES).issubset(SOS_FEATURES))

    def test_activity_counts_use_all_matches_not_only_rolling_five(self):
        state = FeatureState()
        for day in range(8):
            state.update(statistics(day))
        values = state.build(1, 2, BASE + timedelta(days=9))
        self.assertEqual(values["home_matches_last_30d"], 8)
        self.assertEqual(len(state.history[1]), 5)

    def test_partial_raw_coverage_has_deterministic_denominators(self):
        state = FeatureState()
        for day in range(5):
            row = statistics(day, value=None)
            if day == 0:
                row.home_shots = 7
            state.update(row)
        values = state.build(1, 2, BASE + timedelta(days=6))
        self.assertAlmostEqual(values["home_raw_value_coverage"], 1 / 90)
        self.assertAlmostEqual(values["home_raw_metric_dimension_coverage"], 1 / 18)
        self.assertAlmostEqual(values["home_missing_metric_fraction"], 89 / 90)

    def test_future_row_is_excluded_by_as_of_replay(self):
        rows = [statistics(day) for day in (0, 10, 20, 30, 40)]
        future = statistics(100, home_goals=10)

        def replay(source, as_of):
            state = FeatureState()
            for row in source:
                if row.match.start_timestamp < as_of:
                    state.update(row)
            return state.build(1, 2, as_of)

        as_of = BASE + timedelta(days=50)
        self.assertEqual(replay(rows, as_of), replay(rows + [future], as_of))
        state = FeatureState()
        state.update(future)
        with self.assertRaises(ValueError):
            state.build(1, 2, as_of)

    def test_prediction_is_unchanged_by_future_result(self):
        class Rows:
            def __init__(self, values):
                self.values = values
            def iterator(self, chunk_size):
                return iter(self.values)
        class Direct:
            def predict_proba(self, values):
                return np.asarray([[0.5, 0.2, 0.3]])
        class Goals:
            def predict(self, values):
                return np.asarray([1.5])
        predictor = object.__new__(MagicscoreV092Predictor)
        predictor.manifest = {"fit_cutoff": BASE.isoformat(), "frozen_constants": frozen_constants()}
        predictor.direct_model = Direct()
        predictor.sos_home = Goals()
        predictor.sos_away = Goals()
        as_of = BASE + timedelta(days=50)
        target = SimpleNamespace(id=777, home_team_id=1, away_team_id=2,
                                 tournament_id=1, start_timestamp=as_of + timedelta(days=1))
        rows = [statistics(day) for day in (0, 10, 20, 30, 40)]
        future = statistics(100, home_goals=20)
        def query(source):
            return lambda *, before, available_before: Rows(
                [row for row in source if row.match.start_timestamp < before]
            )
        with patch("predictions.services.magicscore_v092.predictor.finished_statistics", side_effect=query(rows)):
            before = predictor.predict(target, as_of)
        with patch("predictions.services.magicscore_v092.predictor.finished_statistics", side_effect=query(rows + [future])):
            after = predictor.predict(target, as_of)
        self.assertEqual(before, after)

    def test_simultaneous_target_results_do_not_enter_each_others_features(self):
        rows = [statistics(day) for day in (0, 10, 20, 30, 40)]
        first = statistics(50, home_goals=10)
        second = statistics(50, home_goals=0)
        second.match.id = second.match_id = 999
        class Query:
            def iterator(self, chunk_size):
                return iter(rows + [first, second])
        with patch("predictions.services.magicscore_v092.features.finished_statistics", return_value=Query()):
            samples = build_training_samples(BASE + timedelta(days=60))
        self.assertEqual(len(samples), 2)
        self.assertEqual(samples[0].direct_features, samples[1].direct_features)

    def test_artifact_manifest_schema_hashes_and_parameters(self):
        # Fit enough synthetic rows to exercise real HGB serialization and validation.
        from predictions.services.magicscore_v092.features import TrainingSample
        samples = []
        for index in range(120):
            outcome = index % 3
            direct = tuple(np.nan if j == 5 and index % 2 else float((index + j) % 7)
                           for j in range(len(DIRECT_FEATURES)))
            sos = direct + tuple(float(index % 5) for _ in range(len(SOS_FEATURES) - len(DIRECT_FEATURES)))
            samples.append(TrainingSample(index, BASE, 1 + int(outcome == 0), int(outcome == 2), outcome, direct, sos))
        with tempfile.TemporaryDirectory() as directory, patch(
            "predictions.services.magicscore_v092.training.build_training_samples", return_value=samples
        ):
            artifact_dir = Path(directory) / "candidate"
            fit_and_save(BASE + timedelta(days=1), artifact_dir)
            predictor = MagicscoreV092Predictor(artifact_dir)
            self.assertEqual(predictor.manifest["frozen_constants"], frozen_constants())
            with self.assertRaises(FileExistsError):
                fit_and_save(BASE + timedelta(days=1), artifact_dir)
            manifest_path = artifact_dir / "manifest.json"
            manifest = json.loads(manifest_path.read_text())
            manifest["features"]["direct"].pop()
            manifest_path.write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, "schema"):
                MagicscoreV092Predictor(artifact_dir)
            manifest["features"]["direct"] = list(DIRECT_FEATURES)
            manifest["frozen_constants"]["form_half_life_days"] = 61
            manifest_path.write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, "frozen constants"):
                MagicscoreV092Predictor(artifact_dir)
            manifest["frozen_constants"] = frozen_constants()
            manifest_path.write_text(json.dumps(manifest))
            (artifact_dir / "direct_1x2.joblib").write_bytes(b"corrupt")
            with self.assertRaisesRegex(ValueError, "SHA256"):
                MagicscoreV092Predictor(artifact_dir)
