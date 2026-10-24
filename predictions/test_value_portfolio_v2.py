"""Unit tests for causal market-wide portfolio selection without database."""
import unittest
from datetime import datetime, timedelta, timezone
from predictions.services.model_arena.value_portfolio_v2 import (
    prepare, pair_below, replay, stats,
)

NOW = datetime(2026, 10, 25, 12, tzinfo=timezone.utc)


def candidate(mid, price, market="OU25", side="OVER", minutes=0, kickoff_hours=3, books=3):
    return {"match_id": mid, "selected_odds": price,
            "selected_market": market, "selected_outcome": side,
            "bookmaker_count": books,
            "decision_asof": (NOW + timedelta(minutes=minutes)).isoformat(),
            "kickoff": (NOW + timedelta(hours=kickoff_hours)).isoformat()}


def result(row, hit=True, kind="FINISHED"):
    return {"match_id": row["match_id"], "selected_market": row["selected_market"],
            "selected_outcome": row["selected_outcome"], "selected_odds": row["selected_odds"],
            "settlement_type": kind, "hit_selected": hit if kind == "FINISHED" else None}


class ValuePortfolioTests(unittest.TestCase):
    def test_all_three_markets_and_three_cutoffs(self):
        raw = [candidate(1, 1.45, "1X2", "D"),
               candidate(2, 1.46, "OU25", "UNDER", minutes=1),
               candidate(3, 1.55, "BTTS", "NO", minutes=2),
               candidate(4, 1.65, "1X2", "A", minutes=3),
               candidate(5, 1.75, "OU25", "OVER", minutes=4)]
        rows, skipped = prepare(raw, [result(x) for x in raw])
        self.assertFalse(skipped)
        policies = replay(rows)
        self.assertEqual(len(policies["HYBRID_150"]["singles"]), 3)
        self.assertEqual(len(policies["HYBRID_150"]["pairs"]), 1)
        self.assertEqual(len(policies["HYBRID_160"]["singles"]), 2)
        self.assertEqual(len(policies["HYBRID_170"]["singles"]), 1)
        self.assertEqual(policies["HYBRID_150"]["pairs"][0]["match_ids"], (1, 2))
        self.assertAlmostEqual(stats(policies["HYBRID_150"]["pairs"])["roi"], 1.117, places=3)

    def test_pending_cannot_affect_selection_or_pairs(self):
        raw = [candidate(1, 1.45, "1X2", "H"), candidate(2, 1.46, minutes=1),
               candidate(3, 1.47, minutes=2)]
        rows, _ = prepare(raw, [result(raw[1]), result(raw[2])])
        pairs = pair_below(rows, 1.50)
        self.assertEqual([p["match_ids"] for p in pairs], [(1, 2)])
        self.assertEqual(pairs[0]["status"], "PENDING")
        self.assertIsNone(pairs[0]["hit"])

    def test_expired_stale_pair_and_min_product(self):
        raw = [candidate(1, 1.40, minutes=0, kickoff_hours=0.01),
               candidate(2, 1.40, minutes=1),
               candidate(3, 1.44, minutes=2)]
        rows, _ = prepare(raw, [])
        self.assertEqual([p["match_ids"] for p in pair_below(rows, 1.50)], [(2, 3)])
        other = [candidate(10, 1.45, minutes=0, kickoff_hours=10),
                 candidate(11, 1.46, minutes=7*60, kickoff_hours=12)]
        rows, _ = prepare(other, [])
        self.assertEqual(pair_below(rows, 1.50), [])

    def test_invalid_bookmakers_prices_and_future(self):
        raw = [candidate(1, 1.50, books=1), candidate(2, float('inf')),
               candidate(3, 1.60, minutes=600), candidate(4, 1.70, "FOULS")]
        rows, skipped = prepare(raw, [])
        self.assertFalse(rows)
        self.assertEqual(set(skipped), {"insufficient_bookmakers", "invalid_odds", "noncausal_decision", "unsupported_market_or_side"})

    def test_duplicate_and_mutating_settlement_fail_closed(self):
        x = candidate(1, 1.50)
        with self.assertRaisesRegex(ValueError, "duplicate frozen candidate"):
            prepare([x, x], [])
        with self.assertRaisesRegex(ValueError, "price mismatch"):
            prepare([x], [{**result(x), "selected_odds": 1.51}])
        with self.assertRaisesRegex(ValueError, "selection identity"):
            prepare([x], [{**result(x), "selected_outcome": "NO"}])

    def test_freeze_identity_required_for_canonical_replay(self):
        raw = [candidate(1, 1.50)]
        with self.assertRaisesRegex(ValueError, "candidate freeze mismatch"):
            prepare(raw, [], expected_freeze="frozen")
        raw[0]["freeze_sha256"] = "frozen"
        with self.assertRaisesRegex(ValueError, "settlement freeze mismatch"):
            prepare(raw, [result(raw[0])], expected_freeze="frozen")

    def test_void_leg_is_repriced_as_single(self):
        raw = [candidate(1, 1.48), candidate(2, 1.48, minutes=1)]
        rows, _ = prepare(raw, [result(raw[0], kind="VOID"), result(raw[1], hit=True)])
        pairs = pair_below(rows, 1.50)
        self.assertEqual(len(pairs), 1)
        self.assertEqual(pairs[0]["status"], "FINISHED")
        self.assertAlmostEqual(pairs[0]["odds"], 1.48 ** 2)
        self.assertAlmostEqual(pairs[0]["effective_odds"], 1.48)
        self.assertEqual(stats(pairs)["void"], 0)
        self.assertAlmostEqual(stats(pairs)["roi"], .48)

    def test_void_leg_plus_losing_leg_is_loss(self):
        raw = [candidate(1, 1.48), candidate(2, 1.48, minutes=1)]
        rows, _ = prepare(raw, [result(raw[0], kind="VOID"), result(raw[1], hit=False)])
        pairs = pair_below(rows, 1.50)
        self.assertEqual(pairs[0]["status"], "FINISHED")
        self.assertEqual(stats(pairs)["roi"], -1)

    def test_void_plus_pending_does_not_hide_future_result(self):
        raw = [candidate(1, 1.48), candidate(2, 1.48, minutes=1)]
        rows, _ = prepare(raw, [result(raw[0], kind="VOID")])
        pairs = pair_below(rows, 1.50)
        self.assertEqual(pairs[0]["status"], "PENDING")
        self.assertIsNone(pairs[0]["effective_odds"])

    def test_double_void_is_refunded(self):
        raw = [candidate(1, 1.48), candidate(2, 1.48, minutes=1)]
        rows, _ = prepare(raw, [result(x, kind="VOID") for x in raw])
        pairs = pair_below(rows, 1.50)
        self.assertEqual(stats(pairs)["void"], 1)
        self.assertIsNone(stats(pairs)["roi"])

    def test_same_day_by_kickoff_and_disjoint(self):
        raw = [candidate(1, 1.48, minutes=0),
               candidate(2, 1.48, minutes=1, kickoff_hours=30),
               candidate(3, 1.48, minutes=2)]
        rows, _ = prepare(raw, [])
        pairs = pair_below(rows, 1.50)
        self.assertEqual([p["match_ids"] for p in pairs], [(1, 3)])
        self.assertNotIn(2, [i for p in pairs for i in p["match_ids"]])


if __name__ == '__main__':
    unittest.main()
