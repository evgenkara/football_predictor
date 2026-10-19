"""No provider HTTP or mutable prediction: mathematical guardrails for PRO."""
import math
from django.test import SimpleTestCase

from predictions.services.pro_analytics_goals import (
    coherent_goal_market_candidate,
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
            with self.assertNumQueries(0):
                coherent_goal_market_candidate(
                    lambda_home=1.0, lambda_away=1.0,
                    target_1x2=(.35, .30, .35),
                )
