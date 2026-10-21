"""Causal/math regression for the experimental corner/yellow count family."""
from datetime import datetime, timedelta, timezone
from django.test import SimpleTestCase

from predictions.services.pro_set_piece_counts import (
    MODEL_VERSION, negative_binomial_over, predict_from_history,
)


class ProSetPieceCountTests(SimpleTestCase):
    def setUp(self):
        self.kickoff = datetime(2026, 10, 21, 18, tzinfo=timezone.utc)
        self.history = []
        for i in range(90):
            home, away = (
                (1, 3) if i % 3 == 0 else
                (4, 2) if i % 3 == 1 else (5, 6)
            )
            self.history.append({
                "match_id": i + 1,
                "kickoff": self.kickoff - timedelta(days=150-i),
                "home_team_id": home, "away_team_id": away,
                "home_corners": 3 + (i % 5),
                "away_corners": 3 + (i % 4),
                "home_yellow_cards": 1 + (i % 3),
                "away_yellow_cards": 1 + (i % 4),
            })

    def test_two_distinct_count_distributions_and_monotone_lines(self):
        result = predict_from_history(self.history, home_id=1,
                                      away_id=2, kickoff=self.kickoff)
        self.assertEqual(result["version"], MODEL_VERSION)
        self.assertEqual(result["status"], "SHADOW_NOT_QUALIFIED")
        self.assertTrue(result["is_experimental"])
        for metric in ("corners", "yellow_cards"):
            values = result[metric]
            self.assertIsNotNone(values)
            self.assertEqual(values["league_matches"], 90)
            self.assertGreater(values["expected_total"], 1)
            self.assertEqual(len(values["lines"]), 4)
            probs = [r["over"] for r in values["lines"]]
            self.assertEqual(probs, sorted(probs, reverse=True))
            for row in values["lines"]:
                self.assertAlmostEqual(row["over"] + row["under"], 1, places=12)
        self.assertNotEqual(result["corners"]["expected_total"],
                            result["yellow_cards"]["expected_total"])
        self.assertEqual([r["label"] for r in result["corners"]["lines"]],
                         ["7.5", "8.5", "9.5", "10.5"])
        self.assertEqual([r["label"] for r in result["yellow_cards"]["lines"]],
                         ["3.5", "4.5", "5.5", "6.5"])

    def test_future_or_unsettled_matches_never_affect_prediction(self):
        baseline = predict_from_history(self.history, home_id=1,
                                        away_id=2, kickoff=self.kickoff)
        poison = {
            "match_id": 999, "home_team_id": 1, "away_team_id": 2,
            "home_corners": 60, "away_corners": 60,
            "home_yellow_cards": 60, "away_yellow_cards": 60,
        }
        extended = self.history + [
            {**poison, "kickoff": self.kickoff + timedelta(hours=5)},
            {**poison, "kickoff": self.kickoff - timedelta(hours=1)},
        ]
        self.assertEqual(
            predict_from_history(extended, home_id=1, away_id=2,
                                 kickoff=self.kickoff), baseline,
        )

    def test_late_backfill_is_never_used_as_historical_prematch_feature(self):
        baseline = predict_from_history(
            self.history, home_id=1, away_id=2, kickoff=self.kickoff,
        )
        late = [
            {**row, "observed_at": self.kickoff + timedelta(hours=1)}
            for row in self.history
        ]
        refused = predict_from_history(
            late, home_id=1, away_id=2, kickoff=self.kickoff,
        )
        self.assertIsNotNone(baseline["corners"])
        self.assertIsNone(refused["corners"])
        self.assertIsNone(refused["yellow_cards"])

    def test_missing_card_data_never_becomes_zero(self):
        only_corners = [{**r, "home_yellow_cards": None,
                         "away_yellow_cards": None} for r in self.history]
        preview = predict_from_history(only_corners, home_id=1,
                                       away_id=2, kickoff=self.kickoff)
        self.assertIsNotNone(preview["corners"])
        self.assertIsNone(preview["yellow_cards"])

    def test_small_samples_are_not_published_as_predictions(self):
        preview = predict_from_history(self.history[:12], home_id=1,
                                       away_id=2, kickoff=self.kickoff)
        self.assertIsNone(preview["corners"])
        self.assertIsNone(preview["yellow_cards"])

    def test_poisson_limit_nb2_and_invalid_inputs(self):
        p = negative_binomial_over(4.5, 1_000_000.0, 3)
        self.assertGreater(p, 0)
        self.assertLess(p, 1)
        self.assertAlmostEqual(negative_binomial_over(0, 4.0, 3), 0)
        with self.assertRaises(ValueError):
            negative_binomial_over(-2, 1.0, 3)
        with self.assertRaises(ValueError):
            predict_from_history(self.history, home_id=1,
                                 away_id=1, kickoff=self.kickoff)

    def test_walk_forward_evaluation_does_not_certify_itself(self):
        from predictions.management.commands.evaluate_pro_set_pieces import evaluate
        first = self.history[0]["kickoff"]
        rows = []
        for i in range(160):
            old = self.history[i % 90]
            row = {**old,
                   "match_id": 1000 + i,
                   "kickoff": first + timedelta(days=i),
                   "observed_at": first + timedelta(days=i, hours=1),
                   "tournament_id": 11}
            rows.append(row)
        result = evaluate(rows)
        self.assertEqual(result["status"], "SHADOW_NOT_QUALIFIED")
        self.assertFalse(result["auto_publish"])
        self.assertIsNotNone(result["holdout"])
        self.assertGreater(
            result["markets"]["corners"]["over_8.5"]["n"], 0,
        )
        self.assertGreater(
            result["markets"]["yellow_cards"]["over_4.5"]["n"], 0,
        )
