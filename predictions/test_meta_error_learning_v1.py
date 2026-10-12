"""Single regression suite: temporal labels, router leakage, losses and abstention."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import unittest

import numpy as np

from predictions.services.model_arena.meta_error_learning_v1 import (
    as_examples, choose, context_vector, derived_experts, experiment, features,
    fit_models, partition, vector,
)


def dataset(n=420):
    start = datetime(2025, 1, 1, tzinfo=timezone.utc)
    feature_rows, targets = [], []
    for i in range(n):
        kickoff = start + timedelta(days=i)
        cutoff = kickoff - timedelta(hours=1)
        captured = (cutoff - timedelta(hours=4)).isoformat()
        market = {"H": .44 + .04 * ((i % 5) / 4), "D": .27, "A": .29 - .04 * ((i % 5) / 4)}
        model = {"H": .46 + .05 * ((i % 5) / 4), "D": .27, "A": .27 - .05 * ((i % 5) / 4)}
        dc = {"H": .43, "D": .29, "A": .28}
        feature_rows.append({
            "match_id": i + 1, "kickoff": kickoff.isoformat(),
            "decision_asof": cutoff.isoformat(), "horizon": "T1",
            "models": {"1X2": {"probability": model, "source": "V091",
                               "state_asof": captured}},
            "markets": {"1X2": {"available": True,
                                "consensus": {"probability": market},
                                "providers": {"prospective_source": {
                                    "available": True, "captured_at": captured}}}},
            "feature_expansion": {"x1": {"m2b": dc}},
            "context": {
                "m17_v3_predictability_router_v1": {
                    "effective_at": captured,
                    "candidate": {"trust_tier": "HIGH_TRUST" if i % 3 else "LOW_TRUST",
                                  "market_confidence": .53, "market_margin": .17,
                                  "actual_outcome": "H", "home_goals": 9}},
                "candidate_matrix_predictability_router_v1": {
                    "effective_at": captured,
                    "candidate": {"ou25_tier": "LOW", "ou25_gap": .18,
                                  "settled_at": "2099-01-01T00:00:00+00:00"}},
            },
        })
        target = {"match_id": i + 1, "kickoff": kickoff.isoformat(),
                  "actual_1x2": ("H", "D", "A")[i % 3],
                  "actual_ou25": "OVER" if i % 2 else "UNDER",
                  "actual_btts": "YES" if i % 2 else "NO",
                  "result_available_at": (kickoff + timedelta(hours=4)).isoformat()}
        targets.append(target)
    return feature_rows, targets


class FixedProb:
    def __init__(self, p):
        self.p = p

    def predict_proba(self, X):
        return np.asarray([[1 - self.p, self.p]] * len(X))


class FixedRegret:
    def __init__(self, value):
        self.value = value

    def predict(self, X):
        return np.asarray([self.value] * len(X))


class MetaErrorLearningTests(unittest.TestCase):
    def test_real_training_and_chronology(self):
        f, t = dataset()
        report, fitted = experiment(f, t)
        self.assertEqual(report["input_matches"], 420)
        self.assertEqual(report["samples"], 420)
        self.assertIn("1X2", fitted)
        self.assertEqual(set(fitted["1X2"]["experts"]), {"V091", "M16G_DC"})
        count = report["markets"]["1X2"]["counts"]
        self.assertGreaterEqual(count["train"], 160)
        self.assertGreaterEqual(count["validation"], 60)
        self.assertGreaterEqual(count["test"], 60)
        self.assertIn(report["markets"]["1X2"]["decision"], {"MARKET_ONLY", "POLICY_RESEARCH"})
        splits, dates = partition(as_examples(f, t)[0])
        val = datetime.fromisoformat(dates["validation_start"])
        test = datetime.fromisoformat(dates["test_start"])
        self.assertTrue(all(row["result_available_at"] <= val for row in splits["TRAIN"]))
        self.assertTrue(all(row["result_available_at"] <= test for row in splits["VALIDATION"]))
        self.assertTrue(set(r["match_id"] for r in splits["TRAIN"]).isdisjoint(
            set(r["match_id"] for r in splits["TEST"])))

    def test_outcomes_never_appear_as_model_features(self):
        f, t = dataset(1)
        rows, _ = as_examples(f, t)
        original = features(rows[0], rows[0]["experts"]["V091"])
        changed = deepcopy(f)
        changed[0]["context"]["m17_v3_predictability_router_v1"]["candidate"]["home_goals"] = 0
        changed[0]["context"]["m17_v3_predictability_router_v1"]["candidate"]["actual_outcome"] = "A"
        changed[0]["context"]["candidate_matrix_predictability_router_v1"]["candidate"]["settled_at"] = "2020-01-01T00:00:00+00:00"
        after = as_examples(changed, t)[0][0]
        np.testing.assert_array_equal(features(after, after["experts"]["V091"]), original)

    def test_future_sources_rejected(self):
        f, t = dataset(1)
        changed = deepcopy(f)
        changed[0]["models"]["1X2"]["state_asof"] = changed[0]["kickoff"]
        with self.assertRaisesRegex(ValueError, "Future model"):
            as_examples(changed, t)
        changed = deepcopy(f)
        changed[0]["markets"]["1X2"]["providers"]["prospective_source"]["captured_at"] = changed[0]["kickoff"]
        with self.assertRaisesRegex(ValueError, "Future market"):
            as_examples(changed, t)
        changed = deepcopy(f)
        changed[0]["context"]["m17_v3_predictability_router_v1"]["effective_at"] = changed[0]["kickoff"]
        with self.assertRaisesRegex(ValueError, "Post-cutoff router"):
            as_examples(changed, t)

    def test_future_labels_do_not_change_training_weights(self):
        f, t = dataset(420)
        examples, _ = as_examples(f, t)
        train = partition(examples)[0]["TRAIN"]
        original = fit_models(train)["1X2"]
        changed = deepcopy(t)
        for item in changed[-50:]:
            item["actual_1x2"] = "A" if item["actual_1x2"] != "A" else "H"
        after = fit_models(partition(as_examples(f, changed)[0])[0]["TRAIN"])["1X2"]
        a = original["experts"]["V091"]["regret"].named_steps["ridge"].coef_
        b = after["experts"]["V091"]["regret"].named_steps["ridge"].coef_
        np.testing.assert_array_equal(a, b)

    def test_policy_supports_market_model_and_no_pick(self):
        f, t = dataset(1)
        row = as_examples(f, t)[0][0]
        trained = {"market_error": FixedProb(.91), "experts": {}}
        self.assertEqual(choose(row, trained)[0], "NO_PICK")
        trained["market_error"] = FixedProb(.35)
        self.assertEqual(choose(row, trained)[0], "MARKET")
        trained["experts"] = {"V091": {"error": FixedProb(.20),
                                       "regret": FixedRegret(-.06)}}
        self.assertEqual(choose(row, trained)[:2], ("MODEL", "V091"))

    def test_invalid_probability_and_missing_market_do_not_fabricate(self):
        f, t = dataset(1)
        changed = deepcopy(f)
        changed[0]["feature_expansion"]["x1"]["m2b"] = {"H": .8, "D": .2}
        rows, _ = as_examples(changed, t)
        self.assertEqual(set(rows[0]["experts"]), {"V091"})
        changed = deepcopy(f)
        changed[0]["markets"]["1X2"]["available"] = False
        rows, skipped = as_examples(changed, t)
        self.assertEqual(rows, [])
        self.assertEqual(skipped["no_market_or_model_1X2"], 1)
        self.assertIsNone(vector({"H": .8, "D": .2}, ("H", "D", "A")))

    def test_m14_is_separate_training_expert_with_point_in_time_guard(self):
        f, t = dataset(1)
        row = f[0]
        cutoff = row["decision_asof"]
        row["models"]["OU25"] = {
            "source": "M16D",
            "probability": {"OVER": .57, "UNDER": .43},
            "state_asof": cutoff,
        }
        row["markets"]["OU25"] = {
            "available": True,
            "consensus": {"probability": {"OVER": .52, "UNDER": .48}},
            "providers": {"source": {"available": True, "captured_at": cutoff}},
        }
        row["feature_expansion"]["ou25"] = {
            "m14": {
                "source": "totals_m14_v1",
                "state_asof": cutoff,
                "method": "BINARY_COMPLEMENT",
                "probability": {"OVER": .64, "UNDER": .36},
            }
        }
        records, _ = as_examples(f, t)
        ou = next(r for r in records if r["family"] == "OU25")
        self.assertIn("M14", ou["experts"])
        self.assertAlmostEqual(ou["experts"]["M14"][0], .64)

        bad = deepcopy(f)
        bad[0]["feature_expansion"]["ou25"]["m14"]["state_asof"] = bad[0]["kickoff"]
        with self.assertRaisesRegex(ValueError, "Future M14"):
            as_examples(bad, t)

    def test_settlement_before_match_is_error(self):
        f, t = dataset(1)
        t[0]["result_available_at"] = (datetime.fromisoformat(t[0]["kickoff"]) -
                                        timedelta(hours=1)).isoformat()
        with self.assertRaisesRegex(ValueError, "Result predates kickoff"):
            as_examples(f, t)


if __name__ == "__main__":
    unittest.main()
