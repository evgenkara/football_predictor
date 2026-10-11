"""Pure, no-DB tests for frozen prospective market/v091 comparison."""
import unittest
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from scripts.alpha_m17_market_vs_v091 import collect, evaluate_pair, metric


class MarketVersusV091Test(unittest.TestCase):
    def test_comparison_uses_same_match_cohort(self):
        rows = [
            {"market_odds": 1.5, "v091_odds": 2.1, "market_correct": True,
             "v091_correct": False, "market_p": .7, "v091_p": .5},
            {"market_odds": 1.2, "v091_odds": 1.8, "market_correct": False,
             "v091_correct": True, "market_p": .8, "v091_p": .6},
        ]
        paired, market, v091 = evaluate_pair(rows)
        self.assertEqual(len(paired), 1)
        self.assertEqual(market["n"], v091["n"])
        self.assertEqual(market["hit"], 1)
        self.assertEqual(v091["hit"], 0)
        self.assertAlmostEqual(metric(rows, "v091")["hit"], .5)

    def test_frozen_candidate_loaded_and_outcomes_verified(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            freeze = {"state": "FROZEN_PROSPECTIVE_SHADOW",
                      "experiment": "m17_v3_predictability_router_v1"}
            payload = json.dumps(freeze).encode("utf-8")
            (root / "prospective_freeze.json").write_bytes(payload)
            sha = hashlib.sha256(payload).hexdigest()
            (root / "prospective_freeze.sha256").write_text(sha)
            candidate = {
                "freeze_sha256": sha, "match_id": 7,
                "kickoff": "2026-10-10T12:00:00+00:00",
                "t24_captured_at": "2026-10-10T08:00:00+00:00",
                "t24_source_updated_at": "2026-10-10T07:00:00+00:00",
                "v091_generated_at": "2026-10-10T06:00:00+00:00",
                "v091_data_cutoff": "2026-10-10T06:00:00+00:00",
                "candidate_created_at": "2026-10-10T09:00:00+00:00",
                "market_predicted_outcome": "H", "v091_predicted_outcome": "A",
                "market_confidence": .6, "v091_p_away": .4,
                "market_median_odds_home": 1.8,
                "market_median_odds_away": 3.1,
                "trust_tier": "HIGH_TRUST",
            }
            settlement = {
                "freeze_sha256": sha, "match_id": 7,
                "settlement_status": "FINISHED",
                "settled_at": "2026-10-11T10:00:00+00:00",
                "actual_outcome": "H",
                "market_correct": True, "v091_correct": False,
            }
            (root / "prospective_candidates.jsonl").write_text(json.dumps(candidate) + "\n")
            (root / "prospective_settlements.jsonl").write_text(json.dumps(settlement) + "\n")
            rows, counts = collect(root)
            self.assertEqual(counts["finished"], 1)
            self.assertEqual(rows[0]["market_odds"], 1.8)
            self.assertEqual(rows[0]["v091_odds"], 3.1)
            self.assertTrue(rows[0]["market_correct"])
            self.assertFalse(rows[0]["v091_correct"])

    def test_empty_population_has_no_metrics(self):
        self.assertEqual(metric([], "market")["n"], 0)
        self.assertIsNone(metric([], "v091")["roi"])


if __name__ == "__main__":
    unittest.main()
