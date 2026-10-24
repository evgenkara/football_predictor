"""Causal no-leak tests, stdlib only for isolated pure scoring."""

import unittest
from datetime import datetime, timedelta, timezone

from predictions.services.telegram_odds_policy import (
    chronological_pairs,
    compare_policies,
    compare_hybrids,
    summarize,
    valid_price,
)

T = datetime(2026, 10, 22, 12, tzinfo=timezone.utc)


def row(pk, odd, win, *, send=0, start=6, match=None, day="2026-10-22", status="SETTLED"):
    return {
        "snapshot_id": pk,
        "match_id": match or pk,
        "day": day,
        "sent_at": T + timedelta(minutes=send),
        "kickoff": T + timedelta(hours=start),
        "status": status,
        "correct": win,
        "odds": odd,
    }


class TelegramOddsPolicyTests(unittest.TestCase):
    def test_prices_and_exact_single_boundaries(self):
        self.assertIsNone(valid_price(None))
        self.assertIsNone(valid_price(float("nan")))
        self.assertIsNone(valid_price(float("inf")))
        self.assertIsNone(valid_price("garbage"))
        r = [row(1, 1.40, True), row(2, 1.50, False),
             row(3, 1.60, True), row(4, 1.70, False)]
        data = compare_policies(r)
        self.assertEqual([data[f"SINGLE_GE_{t:.2f}"]["resolved"]
                          for t in (1.4, 1.5, 1.6, 1.7)], [4, 3, 2, 1])
        self.assertAlmostEqual(data["SINGLE_GE_1.40"]["profit"], -1.0, places=8)

    def test_pair_is_two_legs_distinct_and_min_200(self):
        r = [row(1, 1.40, True, send=0), row(2, 1.40, False, send=2),
             row(3, 1.44, True, send=3), row(4, 1.45, True, send=4)]
        pairs = chronological_pairs(r)
        self.assertEqual(len(pairs), 1)
        self.assertEqual((pairs[0]["first_id"], pairs[0]["second_id"]), (1, 3))
        self.assertAlmostEqual(pairs[0]["odds"], 2.016)

    def test_pending_cannot_be_skipped_with_future_knowledge(self):
        r = [row(1, 1.49, None, status="PENDING", send=0),
             row(2, 1.49, True, send=1), row(3, 1.49, True, send=2)]
        pairs = chronological_pairs(r)
        self.assertEqual(len(pairs), 1)
        self.assertEqual((pairs[0]["first_id"], pairs[0]["second_id"]), (1, 2))
        self.assertEqual(summarize(pairs)["resolved"], 0)
        self.assertEqual(summarize(pairs)["pending"], 1)

    def test_elapsed_unavailable_same_match_and_day_guard(self):
        r = [row(1, 1.49, True, send=0, start=0.01),
             row(2, 1.49, True, send=5, start=6),
             row(3, 1.49, True, send=6, start=6, match=2),
             row(4, 1.49, True, send=7, start=6)]
        pairs = chronological_pairs(r)
        self.assertEqual([(p["first_id"], p["second_id"]) for p in pairs], [(2, 4)])
        r[3]["day"] = "2026-10-23"
        self.assertEqual(chronological_pairs(r), [])

    def test_singles_and_pair_cannot_use_150_leg(self):
        r = [row(1, 1.49, True, send=0), row(2, 1.50, True, send=2)]
        self.assertEqual(chronological_pairs(r), [])
        self.assertEqual(compare_policies(r)["SINGLE_GE_1.50"]["resolved"], 1)

    def test_complete_hybrid_cutoffs_do_not_overlap(self):
        rows = [row(1, 1.45, True, send=0), row(2, 1.46, True, send=1),
                row(3, 1.55, True, send=2), row(4, 1.56, False, send=3),
                row(5, 1.65, True, send=4), row(6, 1.75, False, send=5)]
        data = compare_hybrids(rows)
        self.assertEqual(data["HYBRID_150"]["singles"]["resolved"], 4)
        self.assertEqual(data["HYBRID_150"]["pairs"]["resolved"], 1)
        self.assertEqual(data["HYBRID_160"]["singles"]["resolved"], 2)
        self.assertEqual(data["HYBRID_160"]["pairs"]["resolved"], 2)
        self.assertEqual(data["HYBRID_170"]["singles"]["resolved"], 1)
        self.assertEqual(data["HYBRID_170"]["pairs"]["resolved"], 2)

    def test_void_and_dependent_days(self):
        r = [row(1, 1.45, True), row(2, 1.46, None, status="VOID")]
        pairs = chronological_pairs(r)
        self.assertEqual(summarize(pairs)["void"], 1)
        self.assertEqual(summarize(pairs)["resolved"], 0)
        self.assertIsNone(summarize([r[0]])["roi_day_ci95"])


if __name__ == "__main__":
    unittest.main()
