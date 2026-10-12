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

    def test_no_fabricated_m13_opposite_side(self):
        broken = deepcopy(example_match())
        broken["observations"] = [o for o in broken["observations"]
                                   if o["source"] != "btts_m13_v1" or
                                   o["candidate"]["outcome"] != "NO"]
        row = from_match(broken, horizon="T1")
        self.assertNotIn("BTTS", row["models"])


if __name__ == "__main__":
    unittest.main()
