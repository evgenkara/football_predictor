import json
import tempfile
from datetime import datetime, timedelta, timezone as datetime_timezone
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, TestCase

from football.models import Match, MatchStatistics, RawMatchData, Season, Team, Tournament
from predictions.services.magicscore_v091 import constants as frozen
from predictions.services.magicscore_v091.attack_defense import AttackDefenseState
from predictions.services.magicscore_v091.constants import (
    ATTACK_DEFENSE_LEARNING_RATE,
    ATTACK_DEFENSE_RATING_LIMIT,
    ATTACK_DEFENSE_RATING_SHRINK,
    ATTACK_DEFENSE_WEIGHT,
    DIRECT_1X2_WEIGHT,
    ELO_BASE_RATING,
    ELO_HOME_ADVANTAGE,
    ELO_K_FACTOR,
    HIGH_CONFIDENCE_THRESHOLD,
    LAMBDA_MAX,
    LAMBDA_MIN,
    MODEL_VERSION,
    RAW_METRICS,
    ROLLING_WINDOW,
    SOS_POISSON_WEIGHT,
)
from predictions.services.magicscore_v091.features import (
    DIRECT_FEATURES,
    SOS_FEATURES,
    FeatureState,
    TrainingSample,
    build_training_samples,
)
from predictions.services.magicscore_v091.markets import poisson_1x2, skellam_1x2
from predictions.services.magicscore_v091.predictor import (
    MagicscoreV091Predictor,
    combine_probabilities,
)
from predictions.services.magicscore_v091.training import ARTIFACT_FILENAMES, fit_and_save


def fake_statistics(*, match_id=1, home=1, away=2, home_goals=2, away_goals=1, value=10):
    match = SimpleNamespace(
        id=match_id,
        home_team_id=home,
        away_team_id=away,
        tournament_id=7,
        home_score=home_goals,
        away_score=away_goals,
        start_timestamp=datetime(2024, 1, 1, tzinfo=datetime_timezone.utc),
    )
    fields = {"match": match, "match_id": match_id}
    for metric in RAW_METRICS:
        fields[f"home_{metric}"] = value
        fields[f"away_{metric}"] = value / 2
    return SimpleNamespace(**fields)


class _StatisticsRows:
    def __init__(self, rows):
        self.rows = rows

    def iterator(self, chunk_size):
        return iter(self.rows)


class _DirectParityModel:
    def predict_proba(self, values):
        difference = values[0, 0] - values[0, 2]
        if difference > 3:
            return np.asarray([[0.99, 0.009, 0.001]])
        if difference > 0.5:
            return np.asarray([[0.60, 0.25, 0.15]])
        if difference < -3:
            return np.asarray([[0.001, 0.009, 0.99]])
        if difference < -0.5:
            return np.asarray([[0.15, 0.25, 0.60]])
        return np.asarray([[0.34, 0.32, 0.34]])


class _GoalsParityModel:
    def __init__(self, side):
        self.side = side

    def predict(self, values):
        difference = values[0, 0] - values[0, 2]
        if abs(difference) <= 0.5:
            return np.asarray([1.3])
        favored = 5.5 if abs(difference) > 3 else 2.0
        underdog = 0.2 if abs(difference) > 3 else 0.7
        home_favored = difference > 0
        use_favored = home_favored if self.side == "home" else not home_favored
        return np.asarray([favored if use_favored else underdog])


class BatchInferenceParityTests(SimpleTestCase):
    as_of = datetime(2026, 9, 15, 6, 0, tzinfo=datetime_timezone.utc)

    def _predictor(self):
        predictor = object.__new__(MagicscoreV091Predictor)
        predictor.manifest = {
            "fit_cutoff": "2025-01-01T00:00:00+00:00",
            "frozen_constants": frozen.frozen_constants(),
        }
        predictor.direct_model = _DirectParityModel()
        predictor.sos_home = _GoalsParityModel("home")
        predictor.sos_away = _GoalsParityModel("away")
        return predictor

    def _history(self):
        rows = []
        match_id = 1
        for home, away, home_goals, away_goals in (
            (1, 2, 6, 0),
            (3, 4, 2, 0),
            (5, 6, 1, 1),
            (7, 8, 0, 2),
        ):
            for _ in range(5):
                row = fake_statistics(
                    match_id=match_id,
                    home=home,
                    away=away,
                    home_goals=home_goals,
                    away_goals=away_goals,
                    value=10 + match_id,
                )
                row.match.start_timestamp = self.as_of - timedelta(days=30 - match_id)
                rows.append(row)
                match_id += 1
        return rows

    def _target(self, match_id, home, away):
        return SimpleNamespace(
            id=match_id,
            home_team_id=home,
            away_team_id=away,
            tournament_id=7,
            start_timestamp=self.as_of + timedelta(days=1),
        )

    @patch("predictions.services.magicscore_v091.predictor.finished_statistics")
    def test_legacy_and_batch_outputs_have_exact_representative_parity(self, finished):
        finished.return_value = _StatisticsRows(self._history())
        predictor = self._predictor()
        targets = {
            "high_confidence": self._target(100, 1, 2),
            "home_favorite": self._target(101, 3, 4),
            "balanced": self._target(102, 5, 6),
            "away_favorite": self._target(103, 7, 8),
        }
        legacy = {
            name: predictor.predict(match, self.as_of)
            for name, match in targets.items()
        }
        context = predictor.prepare_batch(self.as_of)
        optimized = {name: context.predict(match) for name, match in targets.items()}

        numeric_paths = (
            (None, "p_home"), (None, "p_draw"), (None, "p_away"),
            (None, "confidence"),
            ("attack_defense", "p_home"), ("attack_defense", "p_draw"),
            ("attack_defense", "p_away"), ("attack_defense", "lambda_home"),
            ("attack_defense", "lambda_away"), ("sos_poisson", "p_home"),
            ("sos_poisson", "p_draw"), ("sos_poisson", "p_away"),
            ("sos_poisson", "lambda_home"), ("sos_poisson", "lambda_away"),
            ("direct", "p_home"), ("direct", "p_draw"), ("direct", "p_away"),
        )
        for name in targets:
            with self.subTest(name=name):
                old = legacy[name]
                new = optimized[name]
                for component, key in numeric_paths:
                    old_value = old[key] if component is None else old[component][key]
                    new_value = new[key] if component is None else new[component][key]
                    self.assertLessEqual(abs(old_value - new_value), 1e-10)
                self.assertEqual(old["predicted_outcome"], new["predicted_outcome"])
                self.assertEqual(old["high_confidence"], new["high_confidence"])
                self.assertEqual(old["metadata"], new["metadata"])
        self.assertEqual(optimized["home_favorite"]["predicted_outcome"], "H")
        self.assertEqual(optimized["away_favorite"]["predicted_outcome"], "A")
        self.assertLess(
            max(optimized["balanced"][key] for key in ("p_home", "p_draw", "p_away"))
            - min(optimized["balanced"][key] for key in ("p_home", "p_draw", "p_away")),
            0.25,
        )
        self.assertTrue(optimized["high_confidence"]["high_confidence"])

    @patch("predictions.services.magicscore_v091.predictor.finished_statistics")
    def test_batch_preserves_insufficient_history_failure(self, finished):
        finished.return_value = _StatisticsRows(self._history())
        predictor = self._predictor()
        target = self._target(104, 9, 3)
        with self.assertRaisesMessage(ValueError, "at least 5 prior matches"):
            predictor.predict(target, self.as_of)
        with self.assertRaisesMessage(ValueError, "at least 5 prior matches"):
            predictor.prepare_batch(self.as_of).predict(target)


class FrozenContractTests(SimpleTestCase):
    def test_frozen_constants(self):
        self.assertEqual(MODEL_VERSION, "magicscore_1x2_v0.9.1")
        self.assertEqual(ROLLING_WINDOW, 5)
        self.assertEqual((ELO_BASE_RATING, ELO_K_FACTOR, ELO_HOME_ADVANTAGE), (1500.0, 20.0, 60.0))
        self.assertEqual(
            (ATTACK_DEFENSE_LEARNING_RATE, ATTACK_DEFENSE_RATING_SHRINK, ATTACK_DEFENSE_RATING_LIMIT),
            (0.035, 0.995, 1.50),
        )
        self.assertEqual((LAMBDA_MIN, LAMBDA_MAX), (0.05, 6.0))
        self.assertEqual(HIGH_CONFIDENCE_THRESHOLD, 0.745)
        self.assertEqual(
            (
                frozen.STARTUP_HOME_GOALS,
                frozen.STARTUP_AWAY_GOALS,
                frozen.MIN_TOURNAMENT_MATCHES,
                frozen.MIN_GLOBAL_MATCHES,
            ),
            (1.50, 1.20, 100, 1000),
        )
        self.assertEqual(
            (
                frozen.HOME_BASELINE_MIN,
                frozen.HOME_BASELINE_MAX,
                frozen.AWAY_BASELINE_MIN,
                frozen.AWAY_BASELINE_MAX,
            ),
            (0.60, 3.00, 0.50, 2.80),
        )
        self.assertEqual(frozen.PROVIDER, "api_football")
        self.assertEqual(frozen.POISSON_MAX_GOALS, 12)
        self.assertEqual(
            frozen.HGB_COMMON_PARAMETERS,
            {
                "learning_rate": 0.05,
                "max_iter": 350,
                "max_leaf_nodes": 31,
                "min_samples_leaf": 40,
                "l2_regularization": 1.0,
                "random_state": 42,
            },
        )
        self.assertEqual(
            frozen.RAW_STATISTICS_FIELDS,
            {metric: (f"home_{metric}", f"away_{metric}") for metric in RAW_METRICS},
        )

    def test_ensemble_weights_sum_to_one(self):
        self.assertAlmostEqual(
            ATTACK_DEFENSE_WEIGHT + SOS_POISSON_WEIGHT + DIRECT_1X2_WEIGHT, 1.0
        )

    def test_direct_feature_order_is_exact_and_deterministic(self):
        expected = ["home_goals_for", "home_goals_against", "away_goals_for", "away_goals_against"]
        for metric in RAW_METRICS:
            expected += [
                f"home_{metric}_for",
                f"home_{metric}_against",
                f"away_{metric}_for",
                f"away_{metric}_against",
            ]
        expected += ["home_elo", "away_elo", "elo_diff"]
        self.assertEqual(DIRECT_FEATURES, tuple(expected))

    def test_sos_feature_order_is_exact_and_deterministic(self):
        self.assertEqual(
            SOS_FEATURES,
            DIRECT_FEATURES
            + (
                "home_recent_opp_elo",
                "away_recent_opp_elo",
                "home_schedule_strength",
                "away_schedule_strength",
                "home_elo_expected_form",
                "away_elo_expected_form",
                "home_elo_residual_form",
                "away_elo_residual_form",
            ),
        )

    def test_current_match_enters_rolling_and_elo_state_only_after_update(self):
        state = FeatureState()
        statistics = fake_statistics(home_goals=9, away_goals=0, value=99)
        before = state.build(1, 2)
        self.assertTrue(np.isnan(before["home_goals_for"]))
        self.assertEqual(before["home_elo"], 1500.0)

        state.update(statistics)
        after = state.build(1, 2)
        self.assertEqual(after["home_goals_for"], 9.0)
        self.assertEqual(after["home_shots_for"], 99.0)
        self.assertGreater(after["home_elo"], 1500.0)
        self.assertLess(after["away_elo"], 1500.0)

    def test_rolling_window_excludes_sixth_oldest_match(self):
        state = FeatureState()
        for index, goals in enumerate(range(1, 7), start=1):
            state.update(fake_statistics(match_id=index, home_goals=goals, value=goals))
        features = state.build(1, 2)
        self.assertEqual(features["home_goals_for"], 4.0)
        self.assertEqual(features["home_shots_for"], 4.0)

    def test_attack_defense_prediction_and_tournament_baseline_use_prior_state(self):
        state = AttackDefenseState()
        before = state.predict(1, 2, 7)
        self.assertEqual(before["lambda_home"], 1.5)
        self.assertEqual(before["lambda_away"], 1.2)
        state.tournament_goal_env[7] = [99, 198.0, 99.0]
        still_startup = state.baselines(7)
        self.assertEqual(still_startup, (1.5, 1.2))
        state.update(1, 2, 7, 2, 1)
        self.assertEqual(state.tournament_goal_env[7][0], 100)
        self.assertEqual(state.baselines(7), (2.0, 1.0))

    def test_attack_defense_shrink_formula_and_limits(self):
        state = AttackDefenseState()
        state.attack[1] = 0.4
        state.defense[2] = -0.2
        lambda_home, _ = state.expected_goals(1, 2, 7)
        expected = ATTACK_DEFENSE_RATING_SHRINK * 0.4 + ATTACK_DEFENSE_LEARNING_RATE * (2 - lambda_home)
        state.update(1, 2, 7, 2, 1)
        self.assertAlmostEqual(state.attack[1], expected)
        state.update(1, 2, 7, 1000, 1000)
        self.assertEqual(state.attack[1], ATTACK_DEFENSE_RATING_LIMIT)
        self.assertEqual(state.attack[2], ATTACK_DEFENSE_RATING_LIMIT)
        self.assertEqual(state.defense[1], -ATTACK_DEFENSE_RATING_LIMIT)
        self.assertEqual(state.defense[2], -ATTACK_DEFENSE_RATING_LIMIT)

    def test_market_probabilities_are_normalized(self):
        for probabilities in (skellam_1x2(1.7, 1.1), poisson_1x2(1.7, 1.1)):
            self.assertAlmostEqual(sum(probabilities.values()), 1.0)

    def test_final_ensemble_confidence_and_threshold(self):
        above = {"p_home": 0.745, "p_draw": 0.1, "p_away": 0.155}
        result = combine_probabilities(above, above, above)
        self.assertAlmostEqual(sum(result[key] for key in ("p_home", "p_draw", "p_away")), 1.0)
        self.assertEqual(result["confidence"], max(result[key] for key in ("p_home", "p_draw", "p_away")))
        self.assertTrue(result["high_confidence"])

        below = {"p_home": 0.744, "p_draw": 0.128, "p_away": 0.128}
        self.assertFalse(combine_probabilities(below, below, below)["high_confidence"])

    def test_direct_classifier_class_order(self):
        from sklearn.ensemble import HistGradientBoostingClassifier

        features = np.arange(270, dtype=float).reshape(90, 3)
        targets = np.tile([0, 1, 2], 30)
        model = HistGradientBoostingClassifier(
            loss="log_loss",
            learning_rate=0.05,
            max_iter=2,
            max_leaf_nodes=31,
            min_samples_leaf=40,
            l2_regularization=1.0,
            random_state=42,
        ).fit(features, targets)
        self.assertEqual(list(model.classes_), [0, 1, 2])

    def test_fit_command_refuses_missing_cutoff(self):
        with self.assertRaises(CommandError):
            call_command("fit_magicscore_v091", output_dir="unused", stdout=StringIO())

    def test_fit_writes_hashed_immutable_artifacts_and_exact_schemas(self):
        samples = []
        for index in range(120):
            outcome = index % 3
            home_goals, away_goals = ((2, 0), (1, 1), (0, 2))[outcome]
            samples.append(
                TrainingSample(
                    match_id=index,
                    kickoff=datetime(2024, 1, 1, tzinfo=datetime_timezone.utc),
                    home_goals=home_goals,
                    away_goals=away_goals,
                    outcome=outcome,
                    direct_features=tuple(
                        float((index + column) % 11)
                        for column in range(len(DIRECT_FEATURES))
                    ),
                    sos_features=tuple(
                        float((index + column) % 13)
                        for column in range(len(SOS_FEATURES))
                    ),
                )
            )

        cutoff = datetime(2025, 1, 1, tzinfo=datetime_timezone.utc)
        with tempfile.TemporaryDirectory() as directory:
            with patch(
                "predictions.services.magicscore_v091.training.build_training_samples",
                return_value=samples,
            ):
                manifest = fit_and_save(cutoff, directory)
                self.assertEqual(manifest["training_sample_count"], 120)
                self.assertEqual(manifest["features"]["direct"], list(DIRECT_FEATURES))
                self.assertEqual(manifest["features"]["sos_poisson"], list(SOS_FEATURES))
                self.assertEqual(set(manifest["sha256"]), set(ARTIFACT_FILENAMES))
                saved = json.loads((Path(directory) / "manifest.json").read_text())
                self.assertEqual(saved, manifest)
                predictor = MagicscoreV091Predictor(directory)
                self.assertEqual(list(predictor.direct_model.classes_), [0, 1, 2])
                with self.assertRaises(FileExistsError):
                    fit_and_save(cutoff, directory)


class PredictionCommandCutoffTests(TestCase):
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
            start_timestamp=datetime.now(datetime_timezone.utc) + timedelta(days=2),
            status="not_started",
        )

    def test_prediction_command_refuses_as_of_at_or_after_kickoff_before_loading_artifacts(self):
        with self.assertRaisesMessage(CommandError, "strictly before target kickoff"):
            call_command(
                "predict_magicscore_v091",
                match_id=self.match.id,
                artifact_dir="does-not-exist",
                as_of=self.match.start_timestamp.isoformat(),
                stdout=StringIO(),
            )

    def test_training_builder_never_uses_target_result_or_statistics_in_own_features(self):
        first_kickoff = datetime(2022, 1, 1, tzinfo=datetime_timezone.utc)
        for index in range(5):
            match = Match.objects.create(
                home_team=self.match.home_team,
                away_team=self.match.away_team,
                tournament=self.match.tournament,
                season=self.match.season,
                start_timestamp=first_kickoff + timedelta(days=index),
                status="finished",
                home_score=1,
                away_score=0,
            )
            self._create_statistics(match, 10)

        target = Match.objects.create(
            home_team=self.match.home_team,
            away_team=self.match.away_team,
            tournament=self.match.tournament,
            season=self.match.season,
            start_timestamp=datetime(2023, 1, 1, tzinfo=datetime_timezone.utc),
            status="finished",
            home_score=99,
            away_score=88,
        )
        self._create_statistics(target, 999)

        samples = build_training_samples(target.start_timestamp + timedelta(seconds=1))
        target_sample = next(sample for sample in samples if sample.match_id == target.id)
        direct = dict(zip(DIRECT_FEATURES, target_sample.direct_features))
        self.assertEqual(direct["home_goals_for"], 1.0)
        self.assertEqual(direct["away_goals_for"], 0.0)
        self.assertEqual(direct["home_shots_for"], 10.0)
        self.assertNotEqual(direct["home_shots_for"], 999.0)

    @staticmethod
    def _create_statistics(match, value):
        raw = RawMatchData.objects.create(
            match=match,
            provider="api_football",
            data_type="statistics",
            data={},
        )
        values = {"match": match, "provider": "api_football", "raw_source": raw}
        for metric in RAW_METRICS:
            values[f"home_{metric}"] = value
            values[f"away_{metric}"] = value / 2
        MatchStatistics.objects.create(**values)
