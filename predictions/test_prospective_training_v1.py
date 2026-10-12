"""Time-causal, market-specific projection regression tests."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import unittest

from predictions.services.model_arena.prospective_training_v1 import build, from_match

K = datetime(2026, 10, 20, 19, tzinfo=timezone.utc)


def observation(source, issued_h, payload, snapshot_id=1, role="MODEL_CANDIDATE"):
    return {
        "source": source,
        "role": role,
        "effective_at": (K - timedelta(hours=issued_h)).isoformat(),
        "snapshot_id": snapshot_id,
        "experiment": "FROZEN_PROSPECTIVE_TEST",
        "candidate": payload,
    }


def example_match():
    m16d = {
        "m16d_over_25": .57, "m16d_under_25": .43,
        "joint_over_25": .53, "joint_under_25": .47,
        "m2b_over_25": .55,
        "market_over_25": .51, "market_under_25": .49,
    }
    m16g = {
        "v091_home": .46, "v091_draw": .26, "v091_away": .28,
        "dc_home": .43, "dc_draw": .29, "dc_away": .28,
        "market_home": .48, "market_draw": .24, "market_away": .28,
    }
    yes = {"outcome": "YES", "captured_at": (K - timedelta(hours=12)).isoformat(),
           "scoring_time": (K - timedelta(hours=10)).isoformat(),
           "m13u_probability": .6, "m2b_btts_probability": .57, "market_probability": .52}
    no = {**yes, "outcome": "NO",
          "m13u_probability": .4, "m2b_btts_probability": .43, "market_probability": .48}
    return {
        "match_id": 7, "kickoff": K.isoformat(), "observations": [
            observation("m16g_1x2_fragility_shadow_v1", 20, m16g),
            observation("goal_distribution_m16d_shadow_v1", 3, m16d),
            observation("goal_distribution_m16d_shadow_v1", .4,
                        {**m16d, "m16d_over_25": .9, "m16d_under_25": .1}, 2),
            observation("btts_m13_v1", 10, yes, 4),
            observation("btts_m13_v1", 10, no, 4),
            observation("candidate_matrix_predictability_router_v1", 8,
                        {"btts_tier": "LOW", "actual_ou25": "UNDER"}, role="ROUTER_CONTEXT"),
        ]
    }


class ProspectiveTrainingTests(unittest.TestCase):
    def test_t1_snapshot_never_consumes_t30min_data(self):
        row = from_match(example_match(), horizon="T1")
        self.assertEqual(set(row["models"]), {"1X2", "OU25", "BTTS"})
        self.assertAlmostEqual(row["models"]["OU25"]["probability"]["OVER"], .57)
        self.assertAlmostEqual(row["markets"]["1X2"]["consensus"]["probability"]["H"], .48)
        self.assertAlmostEqual(row["models"]["BTTS"]["probability"]["YES"], .6)
        self.assertEqual(row["feature_expansion"]["x1"]["m2b"]["D"], .29)
        self.assertIn("candidate_matrix_predictability_router_v1", row["context"])

    def test_older_cutoffs_exclude_future_model_states(self):
        t6 = from_match(example_match(), horizon="T6")
        self.assertNotIn("OU25", t6["models"])
        self.assertIn("1X2", t6["models"])
        self.assertIn("BTTS", t6["models"])
        t24 = from_match(example_match(), horizon="T24")
        self.assertEqual(t24["models"], {})

    def test_targets_are_physically_separate_and_not_backfilled(self):
        f = example_match()
        target = {
            "match_id": 7, "kickoff": K.isoformat(),
            "home_goals": 0, "away_goals": 2,
            "actual_1x2": "A", "actual_ou25": "UNDER", "actual_btts": "NO"
        }
        rows, labels, report = build([f], [target], "T1")
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(labels), 1)
        self.assertNotIn("actual_1x2", str(rows))
        self.assertEqual(report["coverage"]["model_1X2"], 1)
        pending, excluded_targets, _ = build([f], [], "T1")
        self.assertEqual(pending, [])
        self.assertEqual(excluded_targets, [])

    def test_kickoff_mismatch_rejected(self):
        target = {"match_id": 7, "kickoff": (K + timedelta(hours=1)).isoformat()}
        with self.assertRaisesRegex(ValueError, "kickoff mismatch"):
            build([example_match()], [target], "T1")

    def test_m14_actual_expert_and_cutoff(self):
        match = example_match()
        stamp = (K - timedelta(hours=3)).isoformat()
        for side, probability in (("OVER", .62), ("UNDER", .38)):
            match["observations"].append(observation(
                "totals_m14_v1", 3,
                {"line": 2.5, "outcome": side, "m14_probability": probability,
                 "scoring_time": stamp, "captured_at": stamp},
                snapshot_id=51,
            ))
        t1 = from_match(match, horizon="T1")
        m14 = t1["feature_expansion"]["ou25"]["m14"]
        self.assertEqual(m14["method"], "COMPLETE_SIDE_PAIR")
        self.assertAlmostEqual(m14["probability"]["OVER"], .62)
        self.assertNotIn("m14", from_match(match, horizon="T6")["feature_expansion"]["ou25"])

        bad = deepcopy(match)
        for obs in bad["observations"]:
            if obs["source"] == "totals_m14_v1" and obs["candidate"]["outcome"] == "UNDER":
                obs["candidate"]["m14_probability"] = .6
        self.assertNotIn("m14", from_match(bad, horizon="T1")["feature_expansion"]["ou25"])

    def test_fair_market_reference_is_latest_causal_m14_quote(self):
        match = example_match()
        stamp = (K - timedelta(hours=2)).isoformat()
        match["observations"].append(observation(
            "totals_m14_v1", 2,
            {"line": 2.5, "outcome": "OVER", "m14_probability": .6,
             "market_probability": .54, "scoring_time": stamp},
            snapshot_id=62,
        ))
        row = from_match(match, horizon="T1")
        self.assertAlmostEqual(row["models"]["OU25"]["probability"]["OVER"], .57)
        self.assertAlmostEqual(row["markets"]["OU25"]["consensus"]["probability"]["OVER"], .54)

    def test_m14_only_match_enters_totals_without_m16d_intersection(self):
        match = example_match()
        match["observations"] = [
            obs for obs in match["observations"]
            if obs["source"] != "goal_distribution_m16d_shadow_v1"
        ]
        stamp = (K - timedelta(hours=4)).isoformat()
        match["observations"].append(observation(
            "totals_m14_v1", 4,
            {"line": 2.5, "outcome": "UNDER", "m14_probability": .42,
             "market_probability": .46, "scoring_time": stamp},
            snapshot_id=78,
        ))
        row = from_match(match, horizon="T1")
        self.assertEqual(row["models"]["OU25"]["source"], "M14")
        self.assertAlmostEqual(row["models"]["OU25"]["probability"]["OVER"], .58)
        self.assertAlmostEqual(row["markets"]["OU25"]["consensus"]["probability"]["OVER"], .54)
        self.assertTrue(row["markets"]["OU25"]["available"])
        self.assertNotIn("OU25", from_match(match, horizon="T6")["models"])

    def test_m17c_specialist_risk_is_available_as_context(self):
        match = example_match()
        match["observations"].append(observation(
            "m17c_btts_model_decisiveness_shadow_v1", 3,
            {"m13u_probability_yes": .63, "m13u_probability_no": .37,
             "model_gap": .26, "decisiveness_deficit": .74,
             "actual_btts": "NO"},
        ))
        result = from_match(match, horizon="T1")
        candidate = result["context"]["m17c_btts_model_decisiveness_shadow_v1"]["candidate"]
        self.assertAlmostEqual(candidate["model_gap"], .26)
        self.assertNotIn("actual_btts", candidate)
        self.assertNotIn("m17c_btts_model_decisiveness_shadow_v1",
                         from_match(match, horizon="T6")["context"])

    def test_m14_single_side_binary_complement(self):
        match = example_match()
        match["observations"].append(observation(
            "totals_m14_v1", 4,
            {"line": 2.5, "outcome": "UNDER", "m14_probability": .47,
             "scoring_time": (K - timedelta(hours=4)).isoformat()},
            snapshot_id=55,
        ))
        state = from_match(match, horizon="T1")["feature_expansion"]["ou25"]["m14"]
        self.assertAlmostEqual(state["probability"]["OVER"], .53)
        self.assertAlmostEqual(state["probability"]["UNDER"], .47)
        self.assertEqual(state["method"], "BINARY_COMPLEMENT")

    def test_no_fabricated_m13_opposite_side(self):
        broken = deepcopy(example_match())
        broken["observations"] = [o for o in broken["observations"]
                                   if o["source"] != "btts_m13_v1" or
                                   o["candidate"]["outcome"] != "NO"]
        row = from_match(broken, horizon="T1")
        self.assertNotIn("BTTS", row["models"])


if __name__ == "__main__":
    unittest.main()
