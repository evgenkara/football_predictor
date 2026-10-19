"""No provider HTTP or mutable prediction: mathematical guardrails for PRO."""
import math
from django.test import SimpleTestCase

from predictions.services.pro_analytics_goals import (
    coherent_goal_market_candidate,
    exact_score_probability,
)
from predictions.management.commands.evaluate_pro_goal_markets import (
    evaluate_rows,
)


class ProAnalyticsGoalCandidateTests(SimpleTestCase):
    def test_coherent_markets_and_goal_threshold_monotonicity(self):
        values = coherent_goal_market_candidate(
            lambda_home=1.62, lambda_away=1.12,
            target_1x2=(.581, .235, .184),
        )
        self.assertEqual(values["status"], "SHADOW_NOT_QUALIFIED")
        self.assertAlmostEqual(sum(values["one_x_two"].values()), 1.0)
        self.assertEqual(values["one_x_two"]["home"], .581)
        totals = list(values["total_over"].values())
        self.assertTrue(all(a >= b for a, b in zip(totals, totals[1:])))
        for team in values["team_total_over"].values():
            probs = list(team.values())
            self.assertTrue(all(a >= b for a, b in zip(probs, probs[1:])))
        for number in totals + list(values["one_x_two"].values()):
            self.assertTrue(0 <= number <= 1)
        self.assertAlmostEqual(
            values["exact_score_other"]
            + sum(x["p"] for x in values["exact_score_top5"]), 1.0,
        )
        self.assertTrue(all(
            x["p"] >= values["exact_score_top5"][i + 1]["p"]
            for i, x in enumerate(values["exact_score_top5"][:-1])
        ))
        self.assertGreater(values["btts_yes"], 0)

    def test_never_fabricates_invalid_target_or_infinite_goal_rate(self):
        for kwargs in (
            {"lambda_home": -1, "lambda_away": 1,
             "target_1x2": (.5, .3, .2)},
            {"lambda_home": math.nan, "lambda_away": 1,
             "target_1x2": (.5, .3, .2)},
            {"lambda_home": 1, "lambda_away": 1,
             "target_1x2": (.8, .3, .2)},
            {"lambda_home": 1, "lambda_away": 1,
             "target_1x2": (.0, .6, .4)},
            {"lambda_home": 12, "lambda_away": 1,
             "target_1x2": (.9, .05, .05)},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    coherent_goal_market_candidate(**kwargs)

    def test_no_api_or_database_side_effects(self):
        from unittest.mock import patch
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("No HTTP")):
            # SimpleTestCase forbids database queries by default.
            coherent_goal_market_candidate(
                lambda_home=1.0, lambda_away=1.0,
                target_1x2=(.35, .30, .35),
            )


    def test_exact_score_probability_matches_top5_for_one_joint_matrix(self):
        values = coherent_goal_market_candidate(
            lambda_home=1.62, lambda_away=1.12,
            target_1x2=(.581, .235, .184),
        )
        for item in values["exact_score_top5"]:
            score = exact_score_probability(
                lambda_home=1.62, lambda_away=1.12,
                target_1x2=(.581, .235, .184),
                home_goals=item["home"], away_goals=item["away"],
            )
            self.assertAlmostEqual(score, item["p"], places=12)

    def test_chronological_split_never_qualifies_small_history(self):
        from datetime import datetime, timedelta, timezone
        rows = [
            {
                "id": i + 1,
                "kickoff": datetime(2025, 1, 1, tzinfo=timezone.utc)
                           + timedelta(days=i),
                "p_home": .4, "p_draw": .28, "p_away": .32,
                "ad_lambda_home": 1.4, "ad_lambda_away": 1.15,
                "sos_lambda_home": 1.35, "sos_lambda_away": 1.05,
                "home_score": i % 3, "away_score": (i + 1) % 2,
            }
            for i in range(50)
        ]
        result = evaluate_rows(list(reversed(rows)))
        self.assertEqual(result["status"], "SHADOW_NOT_QUALIFIED")
        self.assertEqual(result["reason"], "INSUFFICIENT_CHRONOLOGICAL_TRAIN_TEST")
        self.assertEqual((result["train"], result["test"]), (35, 15))

    def test_chronological_out_of_time_reports_paired_brier_without_publishing(self):
        from datetime import datetime, timedelta, timezone
        rows = [
            {
                "id": i + 1,
                "kickoff": datetime(2025, 1, 1, tzinfo=timezone.utc)
                           + timedelta(days=i),
                "p_home": .4, "p_draw": .28, "p_away": .32,
                "ad_lambda_home": 1.4, "ad_lambda_away": 1.15,
                "sos_lambda_home": 1.35, "sos_lambda_away": 1.05,
                "home_score": i % 3, "away_score": (i + 1) % 2,
            }
            for i in range(140)
        ]
        # SimpleTestCase rejects all database access, so no SQL may run.
        result = evaluate_rows(list(reversed(rows)))
        self.assertEqual(result["status"], "SHADOW_NOT_QUALIFIED")
        self.assertEqual(result["reason"], "OUT_OF_TIME_DESCRIPTIVE_NOT_RELEASE_QUALIFICATION")
        self.assertEqual(result["train"], 98)
        self.assertEqual(result["test"], 42)
        for version in ("ad", "sos"):
            self.assertEqual(result["excluded_test_candidates"][version], 0)
            for market in ("btts", "over_2_5", "home_over_1_5", "away_over_0_5"):
                row = result["market_results"][version][market]
                self.assertEqual(row["n"], 42)
                self.assertIsNotNone(row["delta_brier"])
                self.assertEqual(len(row["ci95"]), 2)
            self.assertEqual(result["market_results"][version]["exact_score"]["n"], 42)
