"""Single focused verification for the real Arena prospective union."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest

from predictions.services.model_arena.prospective_union_v1 import build, run, read_jsonl


KICKOFF = datetime(2026, 10, 15, 18, tzinfo=timezone.utc)
BEFORE = (KICKOFF - timedelta(hours=22)).isoformat()
AFTER = (KICKOFF + timedelta(minutes=3)).isoformat()


def write(root, subdir, name, rows):
    folder = root / subdir
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def candidate(match_id, *, created=BEFORE, **extra):
    return {
        "match_id": match_id, "kickoff": KICKOFF.isoformat(),
        "candidate_created_at": created,
        "experiment": "PROSPECTIVE_TEST",
        **extra,
    }


def settlement(match_id, home=2, away=1):
    return {
        "match_id": match_id, "status": "finished",
        "settled_at": AFTER, "home_goals": home, "away_goals": away,
    }


class ProspectiveUnionTests(unittest.TestCase):
    def test_union_retains_disjoint_matches_and_router_context(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "model_arena"
            write(root, "m17_v3_predictability_router_v1", "prospective_candidates.jsonl",
                  [candidate(10, v091_p_home=.62, actual_outcome="D", home_goals=9)])
            write(root, "m17_v3_predictability_router_v1", "prospective_settlements.jsonl",
                  [settlement(10)])
            write(root, "goal_distribution_m16d_shadow_v1", "prospective_candidates.jsonl",
                  [candidate(10, m16d_over_25=.57), candidate(11, m16d_over_25=.53)])
            write(root, "goal_distribution_m16d_shadow_v1", "prospective_settlements.jsonl",
                  [settlement(10), settlement(11, 0, 0)])
            write(root, "candidate_matrix_predictability_router_v1", "prospective_candidates.jsonl",
                  [candidate(10, ou25_tier="HIGH", btts_tier="LOW")])
            features, labels, report = build(root)
            self.assertEqual([f["match_id"] for f in features], [10, 11])
            self.assertEqual([t["match_id"] for t in labels], [10, 11])
            self.assertEqual(len(features[0]["observations"]), 3)
            self.assertEqual(report["source_count"], 3)
            self.assertEqual(report["settled_matches"], 2)
            self.assertEqual(labels[1]["actual_1x2"], "D")
            x1 = next(x for x in features[0]["observations"] if x["source"] == "m17_v3_predictability_router_v1")
            self.assertEqual(x1["role"], "ROUTER_CONTEXT")
            self.assertNotIn("home_goals", x1["candidate"])
            self.assertNotIn("actual_outcome", x1["candidate"])

    def test_cannot_ingest_postkickoff_or_naive_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write(root, "model", "prospective_candidates.jsonl",
                  [candidate(10, created=AFTER), candidate(11, created="2026-10-15T17:00:00")])
            features, targets, report = build(root)
            self.assertEqual(features, [])
            self.assertEqual(targets, [])
            self.assertEqual(report["integrity"]["post_kickoff_candidate_or_source"], 1)
            self.assertEqual(report["integrity"]["missing_issuance_time"], 1)

    def test_portfolio_observed_at_is_a_real_prospective_timestamp(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write(root, "cross_market_portfolio_v2", "prospective_candidates.jsonl", [
                {"match_id": 24, "kickoff": KICKOFF.isoformat(),
                 "portfolio_observed_at": BEFORE, "source_created_at": BEFORE,
                 "market": "1X2", "outcome": "H", "probability": .55},
                {"match_id": 25, "kickoff": KICKOFF.isoformat(),
                 "portfolio_observed_at": AFTER,
                 "source_created_at": BEFORE, "probability": .6},
            ])
            features, targets, report = build(root)
            self.assertEqual([row["match_id"] for row in features], [24])
            self.assertEqual(features[0]["observations"][0]["role"], "ROUTER_CONTEXT")
            self.assertEqual(report["integrity"]["post_kickoff_candidate_or_source"], 1)
            self.assertEqual(targets, [])

    def test_conflicting_settlements_do_not_become_targets(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for source, score in (("m16d", (1, 0)), ("m13", (0, 1))):
                write(root, source, "prospective_candidates.jsonl", [candidate(9)])
                write(root, source, "prospective_settlements.jsonl",
                      [settlement(9, *score)])
            features, targets, report = build(root)
            self.assertEqual(len(features), 1)
            self.assertEqual(targets, [])
            self.assertEqual(report["integrity"]["conflicting_settlement_matches"], 1)

    def test_deterministic_separate_labels_and_repeatability(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, output = Path(tmp) / "arena", Path(tmp) / "archive"
            write(root, "foo", "prospective_candidates.jsonl",
                  [candidate(1, model_p=.7, hit=True, profit_units=42)])
            first = run(root, output)
            second = run(root, output)
            self.assertEqual(first, second)
            self.assertEqual(first["artifacts"], second["artifacts"])
            feature = list(read_jsonl(output / "prematch_states.jsonl.gz"))[0]
            self.assertEqual(feature["observations"][0]["candidate"]["model_p"], .7)
            self.assertNotIn("hit", feature["observations"][0]["candidate"])
            self.assertNotIn("profit_units", feature["observations"][0]["candidate"])
            self.assertEqual(list(read_jsonl(output / "targets.jsonl.gz")), [])
            self.assertEqual(first["pending_or_unconfirmed"], 1)


if __name__ == "__main__":
    unittest.main()
