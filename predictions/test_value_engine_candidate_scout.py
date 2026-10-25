"""Prospective source-contract and no-leakage tests for all-model 1X2 scout."""
import unittest
from datetime import datetime, timedelta, timezone

from predictions.services.model_arena import value_engine_candidate_scout as scout

START = datetime(2026, 6, 1, tzinfo=timezone.utc)
SHA = "test-freeze"


def candidate(mid=1, day=0, side=0, p=.8, *, snapshot_offset=-5):
    decision = START + timedelta(days=day, minutes=mid % 10)
    captured = decision+timedelta(minutes=snapshot_offset)
    return {
        "match_id": mid, "outcome": side, "outcome_key": scout.OUTCOME_KEYS[side],
        "freeze_sha256": SHA, "frozen_at": decision.isoformat(),
        "snapshot_captured_at": captured.isoformat(),
        "snapshot_source_updated_at": captured.isoformat(),
        "kickoff": (decision+timedelta(hours=1)).isoformat(),
        "snapshot_id": mid, "odds": 1.90, "market_probability": .50,
        "m2b_probability": p, "m3b_probability": .52,
        "m4_probability": .52, "m5_probability": .52,
        "m6_probability": .52, "fp3_avg_probability": .52,
        "rich_avg_probability": .52, "all5_avg_probability": .52,
    }


def settled(row, win=True):
    actual = row["outcome"] if win else (row["outcome"]+1) % 3
    return {"match_id": row["match_id"], "outcome": row["outcome"],
            "outcome_key": row["outcome_key"], "freeze_sha256": SHA,
            "actual_outcome": actual, "hit": win,
            "settled_at": (scout.parse_time(row["kickoff"])+timedelta(hours=1)).isoformat()}


def sample(days=40, count=10, *, win_rate=8):
    candidates, results = [], []
    for day in range(days):
        for idx in range(count):
            raw = candidate(day*1000+idx+1, day)
            candidates.append(raw)
            results.append(settled(raw, win=idx < win_rate))
    return candidates, results


class CandidateScoutTests(unittest.TestCase):
    def test_prepared_causal_snapshot_and_provenance(self):
        raw = candidate()
        tickets, outcomes, excluded = scout.prepare([raw], [settled(raw)], freeze_hash=SHA)
        self.assertEqual(len(tickets), 1)
        self.assertEqual(len(outcomes), 1)
        self.assertFalse(excluded)
        self.assertEqual(tickets[0]["models"]["M2B"], .8)

    def test_noncausal_snapshot_and_unsettled_excluded(self):
        raw = candidate(snapshot_offset=1)
        tickets, _, counters = scout.prepare([raw], [], freeze_hash=SHA)
        self.assertEqual(tickets, [])
        self.assertEqual(counters["noncausal"], 1)
        normal = candidate()
        tickets, _, _ = scout.prepare([normal], [], freeze_hash=SHA)
        choices, evaluated = scout.replay(tickets, {})
        self.assertEqual(choices, [None])
        self.assertEqual(evaluated, [])

    def test_duplicate_or_drifting_match_fails_closed(self):
        raw = candidate()
        with self.assertRaisesRegex(ValueError, "duplicate candidate"):
            scout.prepare([raw, raw], [], freeze_hash=SHA)
        with self.assertRaisesRegex(ValueError, "candidate freeze mismatch"):
            scout.prepare([{**raw, "freeze_sha256": "other"}], [], freeze_hash=SHA)
        other = candidate(side=1)
        other["frozen_at"] = (scout.parse_time(raw["frozen_at"])+timedelta(minutes=1)).isoformat()
        _, _, reason = scout.prepare([raw, other], [], freeze_hash=SHA)
        self.assertEqual(reason["inconsistent_fixture_snapshot"], 2)

    def test_settlement_conflicts_rejected(self):
        raw = candidate()
        with self.assertRaisesRegex(ValueError, "duplicate settlement"):
            scout.prepare([raw], [settled(raw)]*2, freeze_hash=SHA)
        with self.assertRaisesRegex(ValueError, "result/hit identity"):
            scout.prepare([raw], [{**settled(raw), "actual_outcome": 1}], freeze_hash=SHA)

    def test_model_competition_learns_m2b_without_late_targets(self):
        raw, results = sample()
        tickets, labels, excluded = scout.prepare(raw, results, freeze_hash=SHA)
        evidence = scout.fit([(row, labels[(row["match_id"], row["outcome"])]["hit"])
                              for row in tickets])
        self.assertIsNotNone(evidence)
        self.assertEqual(evidence["expert"], "M2B")
        self.assertGreater(evidence["lcb"], 0)
        choices, evaluated = scout.replay(tickets, labels)
        self.assertEqual(len(choices), 400)
        self.assertGreater(sum(x is not None for x in choices), 0)
        self.assertGreater(len(evaluated), 0)
        first = [(x["match_id"], x["expert"]) if x else None for x in choices[:300]]
        labels[(tickets[-1]["match_id"], tickets[-1]["outcome"])]["hit"] = False
        other, _ = scout.replay(tickets, labels)
        self.assertEqual(first, [(x["match_id"], x["expert"]) if x else None
                                 for x in other[:300]])

    def test_no_positive_skill_abstains(self):
        raw, results = sample(win_rate=5)
        for row in raw:
            row["m2b_probability"] = .80
            row["m3b_probability"] = .80
            row["m4_probability"] = .80
            row["m5_probability"] = .80
            row["m6_probability"] = .80
            row["fp3_avg_probability"] = .80
            row["rich_avg_probability"] = .80
            row["all5_avg_probability"] = .80
        tickets, labels, _ = scout.prepare(raw, results, freeze_hash=SHA)
        selections, paid = scout.replay(tickets, labels)
        self.assertTrue(all(x is None for x in selections))
        self.assertEqual(paid, [])


if __name__ == "__main__":
    unittest.main()
