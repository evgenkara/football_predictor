"""PRO 2.0: immutable calendar splits, non-leaky calibration and league evidence."""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from django.test import SimpleTestCase

from predictions.services.pro_goal_temporal_validation import (
    MIN_TRAIN_DAYS, _coherent_joint_matrix, evaluate_temporal_rows,
    _blend_scores, _markets,
)


def _history(days=140, per_day=24):
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    rows = []
    for day in range(days):
        for k in range(per_day):
            rows.append({
                "id": day * per_day + k + 1,
                "kickoff": start + timedelta(days=day, minutes=k * 10),
                "match__tournament_id": k % 8 + 1,
                "home_score": (day + k * 3) % 5,
                "away_score": (day // 3 + k) % 4,
                "p_home": 0.43,
                "p_draw": 0.26,
                "p_away": 0.31,
                "sos_lambda_home": 1.48 + (k % 3) * .07,
                "sos_lambda_away": 1.12 + (k % 4) * .08,
            })
    return rows


class ProGoalTemporalValidationTests(SimpleTestCase):
    def test_insufficient_calendar_coverage_rejects_even_many_rows(self):
        # 67 calendar days yield 25 training days after the two fixed
        # 21-day windows: nonempty training, but below the 60-day minimum.
        output = evaluate_temporal_rows(_history(days=67, per_day=50))
        self.assertEqual(output["status"], "SHADOW_NOT_QUALIFIED")
        self.assertEqual(output["reason"], "INSUFFICIENT_TEMPORAL_COVERAGE")
        self.assertFalse(output["auto_publish"])
        self.assertEqual(output["train"]["n"], 25 * 50)
        self.assertLess(output["train"]["range"]["calendar_days"], MIN_TRAIN_DAYS)

        # Exactly 42 days leaves no training rows. Its range must be None,
        # and the validator must fail closed without dereferencing it.
        empty_train = evaluate_temporal_rows(_history(days=42, per_day=50))
        self.assertEqual(empty_train["reason"], "INSUFFICIENT_TEMPORAL_COVERAGE")
        self.assertEqual(empty_train["train"]["n"], 0)
        self.assertIsNone(empty_train["train"]["range"])

    def test_temporal_fit_is_independent_of_future_test_results(self):
        original = _history()
        with patch(
            "requests.sessions.Session.request",
            side_effect=AssertionError("External HTTP prohibited"),
        ):
            first = evaluate_temporal_rows(original)
        self.assertEqual(first["reason"], "TEMPORAL_EVIDENCE_REQUIRES_PROSPECTIVE_CONFIRMATION")
        self.assertEqual(first["status"], "SHADOW_NOT_QUALIFIED")
        self.assertFalse(first["auto_publish"])
        self.assertEqual(first["train"]["n"], 98 * 24)
        self.assertEqual(first["calibration"]["n"], 21 * 24)
        self.assertEqual(first["test"]["n"], 21 * 24)
        self.assertEqual(first["eligible"]["test_rejected"], 0)
        self.assertEqual(first["exact_score"]["n"], 21 * 24)
        self.assertIsNotNone(first["exact_score"]["day_bootstrap_ci95"])
        self.assertEqual(first["exact_score"]["baseline"], "train_only_unconditional_independent_poisson")
        self.assertEqual(len(first["league_robustness"]["btts"]["top_leagues"]), 8)
        self.assertEqual(len(first["league_robustness"]["exact_score"]["top_leagues"]), 8)
        self.assertIn("delta_log_loss", first["league_robustness"]["exact_score"]["top_leagues"][0])
        # Reverse order cannot change cutoff boundaries or data provenance.
        again = evaluate_temporal_rows(list(reversed(original)))
        self.assertEqual(first, again)
        # Mutating *only* test outcomes must never change the fitted weight
        # or the training-only historical baseline.
        test_start = datetime.fromisoformat(
            first["cutoffs"]["test_start_utc"]
        ).date()
        for row in original:
            if row["kickoff"].date() >= test_start:
                row["home_score"] = 0
                row["away_score"] = 0
        shifted = evaluate_temporal_rows(original)
        self.assertEqual(first["calibration_fit"], shifted["calibration_fit"])
        self.assertEqual(first["train_baseline"], shifted["train_baseline"])
        self.assertNotEqual(first["exact_score"]["delta"], shifted["exact_score"]["delta"])

    def test_one_global_blend_preserves_1x2_and_monotonic_markets(self):
        prior, _ = _coherent_joint_matrix(
            lambda_home=1.65, lambda_away=1.23,
            target_1x2=(0.52, 0.24, 0.24),
        )
        model, _ = _coherent_joint_matrix(
            lambda_home=1.75, lambda_away=1.13,
            target_1x2=(0.52, 0.24, 0.24),
        )
        weight = 0.75
        mix = [[(1 - weight) * prior[i][j] + weight * model[i][j]
                for j in range(14)] for i in range(14)]
        self.assertAlmostEqual(sum(sum(row) for row in mix), 1, places=9)
        self.assertAlmostEqual(
            sum(mix[i][j] for i in range(14) for j in range(14) if i > j),
            .52, places=9,
        )
        self.assertAlmostEqual(
            sum(mix[i][i] for i in range(14)), .24, places=9,
        )
        scores = _markets(mix)
        from_two = _blend_scores(prior, model, weight)
        for name, p in scores.items():
            self.assertAlmostEqual(p, from_two[name], places=12)
            self.assertTrue(0 <= p <= 1)
        self.assertLessEqual(scores["btts"], scores["away_over_0_5"] + 1e-12)


    def test_historical_ft_prior_unlocks_genuine_calibration_without_fake_forecasts(self):
        # Exactly 36 days of real *forecast* history cannot train v2.
        recent = _history(days=36, per_day=32)
        missing = evaluate_temporal_rows(recent)
        self.assertEqual(missing["reason"], "INSUFFICIENT_TEMPORAL_COVERAGE")

        # But older completed fixtures can build a prior before Jan 2, 2026.
        history_start = datetime(2025, 9, 1, tzinfo=timezone.utc)
        history = [
            {"id": i + 1,
             "kickoff": history_start + timedelta(days=i // 30,
                                                  minutes=i % 30),
             "home_score": i % 4,
             "away_score": (i // 7) % 4}
            for i in range(105 * 30)
        ]
        report = evaluate_temporal_rows(
            recent, calibration_days=21, test_days=14,
            historical_rows=history,
        )
        self.assertEqual(report["status"], "SHADOW_NOT_QUALIFIED")
        self.assertFalse(report["auto_publish"])
        self.assertEqual(report["reason"], "TEMPORAL_EVIDENCE_REQUIRES_PROSPECTIVE_CONFIRMATION")
        self.assertEqual(report["train"]["source"], "historical_verified_ft_results")
        self.assertEqual(report["train"]["n"], len(history))
        self.assertEqual(report["calibration"]["n"], 21 * 32)
        self.assertEqual(report["test"]["n"], 14 * 32)
        self.assertEqual(report["eligible"]["test_rejected"], 0)
        self.assertEqual(report["league_robustness"]["btts"]["leagues_with_50plus"], 8)
        self.assertEqual(report["exact_score"]["baseline"], "train_only_unconditional_independent_poisson")
        self.assertIn("evidence", report["exact_score"])
        for market in ("btts", "over_2_5", "home_over_1_5", "away_over_0_5"):
            self.assertEqual(report["markets"][market]["n"], 14 * 32)
            self.assertIn("evidence", report["markets"][market])
        # Deliberately inject a *later* match into historical input.
        # The service must discard it before baseline fitting.
        injected = history + [{
            "id": 990000,
            "kickoff": datetime(2026, 2, 1, tzinfo=timezone.utc),
            "home_score": 200,
            "away_score": 200,
        }]
        after = evaluate_temporal_rows(
            recent, calibration_days=21, test_days=14,
            historical_rows=injected,
        )
        self.assertEqual(report, after)

    def test_historical_prior_never_skips_minimum_train_days(self):
        recent = _history(days=36, per_day=24)
        # 40 historical days are insufficient despite many matches.
        short_history = [
            {"id": i, "kickoff": datetime(2025, 12, 1, tzinfo=timezone.utc)
             + timedelta(days=i // 30),
             "home_score": i % 4, "away_score": (i // 3) % 3}
            for i in range(40 * 30)
        ]
        result = evaluate_temporal_rows(
            recent, calibration_days=21, test_days=14,
            historical_rows=short_history,
        )
        self.assertEqual(result["reason"], "INSUFFICIENT_TEMPORAL_COVERAGE")
        self.assertFalse(result["auto_publish"])
