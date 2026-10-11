"""Offline standard-library tests; do not touch project artifacts or Django DB."""
from __future__ import annotations

import contextlib
import json
import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest import mock

from predictions.services.model_arena import express_router_v11 as m


T0 = datetime(2026, 10, 10, 10, tzinfo=timezone.utc)
FREEZE_TIME = T0 - timedelta(hours=1)
SHA = "f" * 64


def leg(mid, odds, kickoff=None, observed=None):
    return {"match_id": mid, "selected_odds": odds, "eligible": True,
            "freeze_sha256": SHA, "kyiv_date": "2026-10-11",
            "kickoff": (kickoff or T0 + timedelta(hours=24)).isoformat(),
            "observed_at": (observed or T0).isoformat(),
            "decision_asof": (T0 - timedelta(minutes=5)).isoformat(),
            "selected_market": "1X2", "selected_outcome": "H"}


class ExpressV11Test(unittest.TestCase):
    def test_policy_bounds_and_two_leg_threshold(self):
        legs = [leg(1, 1.35), leg(2, 1.50), leg(3, 1.40), leg(4, 1.45)]
        e = m.make_portfolio(legs, [], T0, SHA)
        self.assertEqual(len(e), 2)
        self.assertTrue(all(x["leg_count"] == 2 for x in e))
        self.assertTrue(all(x["combined_odds"] >= 2 for x in e))
        self.assertEqual({a["match_id"] for x in e for a in x["legs"]}, {1, 2, 3, 4})

    def test_three_legs_when_pairs_impossible(self):
        e = m.make_portfolio([leg(1, 1.3), leg(2, 1.35), leg(3, 1.39)], [], T0, SHA)
        self.assertEqual(len(e), 1)
        self.assertEqual(e[0]["leg_count"], 3)
        self.assertGreaterEqual(e[0]["combined_odds"], 2)

    def test_no_daily_quota_many_disjoint(self):
        legs = [leg(i, 1.49) for i in range(1, 11)]
        e = m.make_portfolio(legs, [], T0, SHA)
        self.assertEqual(len(e), 5)
        self.assertEqual(len({x["express_id"] for x in e}), 5)
        self.assertEqual(len({a["match_id"] for x in e for a in x["legs"]}), 10)

    def test_repeat_run_and_pre_kickoff_guard(self):
        l = [leg(i, 1.5) for i in range(1, 5)]
        existing = m.make_portfolio(l, [], T0, SHA)
        self.assertEqual(m.make_portfolio(l, existing, T0, SHA), [])
        self.assertEqual(m.make_portfolio([leg(20, 1.5, kickoff=T0), leg(21, 1.5)],
                                          [], T0, SHA), [])

    def test_existing_duplicate_fixture_fails_closed(self):
        e = m.make_portfolio([leg(1, 1.5), leg(2, 1.5)], [], T0, SHA)
        with self.assertRaises(RuntimeError):
            m.make_portfolio([], e + e, T0, SHA)

    def test_evaluate_parent_causal_snapshot(self):
        dt = lambda hours: (T0 + timedelta(hours=hours)).isoformat()
        parent = {"match_id": 100, "freeze_sha256": m.PARENT_SHA,
                  "kickoff": dt(25), "decision_asof": dt(-0.1),
                  "selected_market": "1X2", "selected_outcome": "A",
                  "goal_state_asof": dt(-1), "x1_state_asof": dt(-0.5)}
        matrix = {"feature_asof": dt(-1), "x1_t24_captured_at": dt(-0.5),
                  "x1_available": True, "x1_market_predicted_outcome": "A",
                  "x1_market_median_odds_away": 1.50}
        row, reason = m.evaluate(parent, matrix, FREEZE_TIME, T0, SHA)
        self.assertTrue(row["eligible"])
        self.assertEqual(reason, "ELIGIBLE")
        self.assertEqual(row["selected_odds"], 1.5)
        matrix["x1_t24_captured_at"] = dt(0.1)
        row, reason = m.evaluate(parent, matrix, FREEZE_TIME, T0, SHA)
        self.assertFalse(row["eligible"])
        self.assertEqual(reason, "REJECT_STATE_MISMATCH_OR_LOOKAHEAD")
        parent["decision_asof"] = dt(-2)
        row, reason = m.evaluate(parent, matrix, FREEZE_TIME, T0, SHA)
        self.assertIsNone(row)
        self.assertEqual(reason, "BEFORE_FREEZE")

    @contextlib.contextmanager
    def fixture_files(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            artifacts = d / "artifacts"
            artifacts.mkdir()
            freezing = artifacts / "prospective_freeze.json"
            freezing.write_text(json.dumps({"frozen_at": FREEZE_TIME.isoformat()}))
            source = artifacts / "pairwise_settlements.jsonl"
            patches = [mock.patch.object(m, "ARTIFACTS", artifacts),
                       mock.patch.object(m, "FREEZE", freezing),
                       mock.patch.object(m, "LEGS", artifacts / "legs.jsonl"),
                       mock.patch.object(m, "EXPRESSES", artifacts / "expresses.jsonl"),
                       mock.patch.object(m, "SETTLEMENTS", artifacts / "settlements.jsonl"),
                       mock.patch.object(m, "PARENT_SETTLEMENTS", source),
                       mock.patch.object(m, "LOCK", artifacts / ".lock"),
                       mock.patch.object(m, "load_freeze", return_value=(
                           {"frozen_at": FREEZE_TIME.isoformat()}, SHA))]
            with contextlib.ExitStack() as stack:
                for p in patches:
                    stack.enter_context(p)
                yield artifacts, source

    def test_settlement_multi_express_partial_void_and_idempotency(self):
        with self.fixture_files() as (d, source):
            legs = [leg(i, 1.45) for i in range(1, 7)]
            e = m.make_portfolio(legs, [], T0, SHA)
            self.assertEqual(len(e), 3)
            m.append_jsonl(m.EXPRESSES, e)
            hits = {1: True, 2: True, 3: False, 4: True, 5: True, 6: True}
            lines = []
            for mid in range(1, 7):
                typ = "VOID" if mid == 6 else "FINISHED"
                lines.append({"match_id": mid, "settlement_type": typ,
                              "hit_selected": hits[mid]})
            m.append_jsonl(source, lines)
            first = m.settle(now=T0 + timedelta(days=2))
            self.assertEqual(first["new_settlements"], 3)
            self.assertEqual(m.settle(now=T0 + timedelta(days=2))["new_settlements"], 0)
            rows = m.jsonl(m.SETTLEMENTS)
            self.assertEqual(len(rows), 3)
            self.assertEqual(len({r["express_id"] for r in rows}), 3)
            self.assertEqual(sum(r["profit"] == -1 for r in rows), 1)
            self.assertEqual(sum(r["hit"] is True for r in rows), 2)
            self.assertTrue(any(abs(r["effective_odds"] - 1.45) < 1e-6 for r in rows))

    def test_full_collect_settle_report_with_timestamps(self):
        with self.fixture_files() as (d, settlements_path):
            source = d / "parents.jsonl"
            snapshot = (T0 - timedelta(minutes=10)).isoformat()
            kickoff = (T0 + timedelta(hours=25)).isoformat()
            parent = []
            matrix = {}
            for mid in range(10, 16):
                parent.append({"match_id": mid, "freeze_sha256": m.PARENT_SHA,
                               "selected_market": "1X2", "selected_outcome": "H",
                               "decision_asof": (T0 - timedelta(minutes=5)).isoformat(),
                               "kickoff": kickoff, "goal_state_asof": snapshot,
                               "x1_state_asof": snapshot})
                matrix[mid] = {"feature_asof": snapshot, "x1_t24_captured_at": snapshot,
                               "x1_available": True, "x1_market_predicted_outcome": "H",
                               "x1_market_median_odds_home": 1.49}
            m.append_jsonl(source, parent)
            with mock.patch.object(m, "PARENT_CANDIDATES", source), \
                 mock.patch.object(m, "matrix_for", return_value=matrix):
                pre = m.collect(now=T0, dry_run=True)
                self.assertEqual(pre["new_expresses"], 3)
                self.assertFalse(m.EXPRESSES.exists())
                first = m.collect(now=T0)
                again = m.collect(now=T0)
            self.assertEqual(first["new_leg_evaluations"], 6)
            self.assertEqual(first["new_expresses"], 3)
            self.assertEqual(again["new_expresses"], 0)
            self.assertEqual(len(m.jsonl(m.EXPRESSES)), 3)
            self.assertEqual(len(m.jsonl(m.LEGS)), 6)
            m.append_jsonl(settlements_path, [{"match_id": mid, "settlement_type": "FINISHED",
                                               "hit_selected": True} for mid in range(10, 16)])
            self.assertEqual(m.settle(now=T0 + timedelta(days=2))["new_settlements"], 3)
            payload, message = m.report()
            self.assertEqual(payload["expresses"], 3)
            self.assertEqual(payload["pending"], 0)
            self.assertEqual(payload["performance"]["n_resolved"], 3)
            self.assertGreater(payload["performance"]["total_profit_1u_stake"], 0)
            self.assertTrue(m.REPORT_JSON.is_file())
            self.assertIn("PROSPECTIVE", message)

    def test_refund_only_if_all_legs_void(self):
        with self.fixture_files() as (d, source):
            e = m.make_portfolio([leg(1, 1.5), leg(2, 1.5)], [], T0, SHA)
            m.append_jsonl(m.EXPRESSES, e)
            m.append_jsonl(source, [{"match_id": 1, "settlement_type": "VOID"},
                                    {"match_id": 2, "settlement_type": "VOID"}])
            result = m.settle(now=T0 + timedelta(days=2))
            self.assertEqual(result["refunded"], 1)
            row = m.jsonl(m.SETTLEMENTS)[0]
            self.assertEqual(row["profit"], 0)
            self.assertIsNone(row["hit"])

    def test_no_retrospective_collect_on_frozen(self):
        with self.fixture_files() as (d, source):
            parent_path = d / "parent_candidates.jsonl"
            m.append_jsonl(parent_path, [{"match_id": 7, "freeze_sha256": m.PARENT_SHA,
                                           "decision_asof": (FREEZE_TIME - timedelta(seconds=1)).isoformat(),
                                           "kickoff": (T0 + timedelta(hours=20)).isoformat()}])
            with mock.patch.object(m, "PARENT_CANDIDATES", parent_path), \
                 mock.patch.object(m, "matrix_for", side_effect=AssertionError("matrix should not be loaded")):
                result = m.collect(now=T0)
            self.assertEqual(result["new_leg_evaluations"], 0)
            self.assertEqual(result["new_expresses"], 0)
            self.assertEqual(result["reasons"], {"BEFORE_FREEZE": 1})


if __name__ == "__main__":
    unittest.main()
