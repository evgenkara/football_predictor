"""Synthetic contract tests; no DB, no remote sources."""

from datetime import datetime, timedelta, timezone
from unittest import TestCase

from predictions.services.model_arena.correctness_v1 import (
    FEATURE_NAMES, chronological_split, compare_fixed_volume,
    features, make_estimator, _array,
)


class CorrectnessV1Tests(TestCase):
    def row(self, i, *, odds=1.8):
        kickoff = datetime(2024, 1, 1, tzinfo=timezone.utc) + timedelta(days=i)
        p = 0.50 + (i % 12) * 0.02
        return {
            "match_id": i + 1000, "kickoff": kickoff,
            "decision_at": kickoff - timedelta(days=1),
            "outcome": "H", "model_probs": (p, (1-p)/2, (1-p)/2),
            "market_probs": (0.55, 0.25, 0.20),
            "p": p, "market_p": 0.55, "odds": odds,
            "books": 5, "hours_to_kickoff": 24,
            "prediction_age_hours": 5,
            "correct": int(i % 3 != 0),
        }

    def test_features_only_read_prematch_information(self):
        row = self.row(1)
        prior = features(row)
        row["correct"] = 1 - row["correct"]
        self.assertEqual(prior, features(row))
        self.assertEqual(len(prior), len(FEATURE_NAMES))

    def test_chronology_embargo(self):
        train, dev, test = chronological_split([self.row(i) for i in range(600)])
        self.assertGreaterEqual(len(train), 300)
        self.assertGreaterEqual(len(dev), 50)
        self.assertGreaterEqual(len(test), 100)
        self.assertGreater((dev[0]["kickoff"] - train[-1]["kickoff"]).total_seconds(), 48*3600)
        self.assertGreater((test[0]["kickoff"] - dev[-1]["kickoff"]).total_seconds(), 48*3600)
        self.assertFalse({r["match_id"] for r in train} & {r["match_id"] for r in test})

    def test_equal_volume_odds_matched_ranking(self):
        rows = [self.row(i, odds=1.50 if i % 2 else 2.2) for i in range(60)]
        result = compare_fixed_volume(rows, [0.7 if i % 3 else 0.4 for i in range(60)])
        self.assertGreater(result["model"]["n"], 0)
        self.assertEqual(len({r["n"] for r in result.values()}), 1)

    def test_estimator_can_fit_and_predict(self):
        rows = [self.row(i) for i in range(75)]
        estimator = make_estimator()
        estimator.fit(_array(rows[:60]), [r["correct"] for r in rows[:60]])
        scores = estimator.predict_proba(_array(rows[60:]))[:, 1]
        self.assertEqual(len(scores), 15)
        self.assertTrue(all(0 <= s <= 1 for s in scores))
