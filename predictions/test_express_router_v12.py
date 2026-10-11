"""Offline causal / disjoint / settlement tests for v1.2 OPEN shadow."""
import contextlib
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from predictions.services.model_arena import express_router_v12 as m

T = datetime(2026, 10, 11, 9, tzinfo=timezone.utc)
FROZEN = T - timedelta(hours=1)
SHA = "e" * 64


def iso(hours=0):
    return (T + timedelta(hours=hours)).isoformat()


def inputs(mid, market, side, odds, kickoff=None):
    frozen_goal = iso(-0.3)
    parent = {"match_id": mid, "freeze_sha256": m.PARENT_SHA,
              "kickoff": kickoff or iso(24), "decision_asof": iso(-0.1),
              "goal_state_asof": frozen_goal, "x1_state_asof": iso(-0.2),
              "selected_market": market, "selected_outcome": side,
              "outcome_1x2": side if market == "1X2" else "H",
              "outcome_btts": side if market == "BTTS" else "YES",
              "outcome_ou25": side if market == "OU25" else "OVER"}
    matrix = {"match_id": mid, "kickoff": parent["kickoff"],
              "feature_asof": frozen_goal,
              "x1_t24_captured_at": iso(-0.2), "x1_available": True,
              "x1_market_predicted_outcome": side if market == "1X2" else "H",
              "x1_market_median_odds_home": odds,
              "x1_market_median_odds_away": odds,
              "x1_market_p_home": 0.6, "x1_market_p_away": 0.6,
              "ou25_selected_side": side if market == "OU25" else "OVER",
              "ou25_odds_over": odds, "ou25_odds_under": odds,
              "ou25_market_over": 0.55, "ou25_market_under": 0.45,
              "btts_selected_side": side if market == "BTTS" else "YES",
              "btts_odds_yes": odds, "btts_odds_no": odds,
              "btts_market_yes": 0.53, "btts_market_no": 0.47}
    return parent, matrix


@contextlib.contextmanager
def files():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        parent = root / "parents.jsonl"
        outcome = root / "settlement_source.jsonl"
        props = {"ARTIFACTS": root, "LEGS": root / "legs.jsonl",
                 "EXPRESSES": root / "expresses.jsonl",
                 "SETTLEMENTS": root / "settlements.jsonl",
                 "REPORT_JSON": root / "report.json",
                 "REPORT_TXT": root / "report.txt",
                 "LOCK": root / ".lock",
                 "PARENT_CANDIDATES": parent,
                 "PARENT_SETTLEMENTS": outcome}
        with contextlib.ExitStack() as stack:
            for name, value in props.items():
                stack.enter_context(mock.patch.object(m, name, value))
            stack.enter_context(mock.patch.object(m, "load_freeze", return_value=({"frozen_at": FROZEN.isoformat()}, SHA)))
            yield root, parent, outcome


class OpenExpressTests(unittest.TestCase):
    def test_market_1x2_open_odds(self):
        p, r = inputs(1, "1X2", "H", 4.50)
        row, status = m.evaluate(p, r, FROZEN, T, SHA)
        self.assertEqual(status, "ELIGIBLE")
        self.assertEqual(row["selected_odds"], 4.5)
        self.assertIsNone(row["estimated_ev"])
        self.assertIsNone(row["model_calibrated_probability"])

    def test_btts_yes_no_and_ou25_over_under(self):
        for n, (market, side, odd) in enumerate((("BTTS", "YES", 1.8),
                                                  ("BTTS", "NO", 2.5),
                                                  ("OU25", "OVER", 1.6),
                                                  ("OU25", "UNDER", 3.75)), 1):
            with self.subTest(market=market, side=side):
                p, r = inputs(n, market, side, odd)
                row, status = m.evaluate(p, r, FROZEN, T, SHA)
                self.assertEqual(status, "ELIGIBLE")
                self.assertEqual(row["selected_odds"], odd)

    def test_no_double_chance_without_proven_source(self):
        p, r = inputs(3, "DOUBLE_CHANCE", "1X", 1.4)
        row, why = m.evaluate(p, r, FROZEN, T, SHA)
        self.assertEqual(why, "REJECT_MARKET")
        self.assertFalse(row["eligible"])

    def test_low_odds_and_bad_price(self):
        p, r = inputs(3, "BTTS", "YES", 1.29)
        row, why = m.evaluate(p, r, FROZEN, T, SHA)
        self.assertEqual(why, "REJECT_ODDS_MIN")
        r["btts_odds_yes"] = float("nan")
        row, why = m.evaluate(p, r, FROZEN, T, SHA)
        self.assertEqual(why, "REJECT_INVALID_PRICE")

    def test_strict_goal_state_and_kickoff(self):
        p, r = inputs(3, "OU25", "OVER", 1.5)
        r["feature_asof"] = iso(1)
        row, why = m.evaluate(p, r, FROZEN, T, SHA)
        self.assertIsNone(row)
        self.assertEqual(why, "RETRY_GOAL_STATE_DRIFT")
        p, r = inputs(3, "OU25", "OVER", 1.5)
        r["kickoff"] = iso(30)
        row, why = m.evaluate(p, r, FROZEN, T, SHA)
        self.assertIsNone(row)
        self.assertEqual(why, "RETRY_KICKOFF_MISMATCH")

    def test_no_pre_freeze_or_started(self):
        p, r = inputs(3, "OU25", "OVER", 1.5)
        p["decision_asof"] = (FROZEN - timedelta(seconds=1)).isoformat()
        row, why = m.evaluate(p, r, FROZEN, T, SHA)
        self.assertIsNone(row)
        self.assertEqual(why, "BEFORE_FREEZE")
        p, r = inputs(3, "OU25", "OVER", 1.5, kickoff=iso(-1))
        row, why = m.evaluate(p, r, FROZEN, T, SHA)
        self.assertIsNone(row)
        self.assertEqual(why, "NON_CAUSAL_OR_EXPIRED")

    def test_portfolio_open_high_odds_and_disjoint(self):
        candidates = []
        for n, o in enumerate((1.30, 1.40, 1.50, 1.70, 2.30, 3.80), 1):
            p, r = inputs(n, "BTTS", "YES", o)
            candidate, why = m.evaluate(p, r, FROZEN, T, SHA)
            self.assertEqual(why, "ELIGIBLE")
            candidates.append(candidate)
        grouped = m.make_portfolio(candidates, [], T, SHA)
        self.assertEqual(len(grouped), 3)
        self.assertTrue(all(x["combined_odds"] >= 2 for x in grouped))
        self.assertEqual(len({leg["match_id"] for x in grouped for leg in x["legs"]}), 6)
        self.assertEqual(m.make_portfolio(candidates, grouped, T, SHA), [])

    def test_collect_cross_market_dry_run_idempotent(self):
        with files() as (root, parent_path, _):
            ps, matrix = [], {}
            for n, (market, side, o) in enumerate((("1X2", "H", 1.4),
                                                    ("BTTS", "YES", 1.9),
                                                    ("OU25", "UNDER", 2.4),
                                                    ("BTTS", "NO", 1.7)), 1):
                p, row = inputs(n, market, side, o)
                ps.append(p)
                matrix[n] = row
            m.append_jsonl(parent_path, ps)
            with mock.patch.object(m, "matrix_for", return_value=matrix) as loader:
                dry = m.collect(now=T, dry_run=True)
                self.assertEqual(dry["eligible_new"], 4)
                self.assertFalse(m.LEGS.exists())
                one = m.collect(now=T)
                two = m.collect(now=T)
                self.assertEqual(loader.call_args_list[0].args[0], {1, 2, 3, 4})
            self.assertEqual(one["new_expresses"], 2)
            self.assertEqual(two["new_expresses"], 0)
            self.assertEqual(len(m.jsonl(m.LEGS)), 4)

    def test_collect_retries_missing_and_drifted_matrix(self):
        with files() as (root, parent_path, _):
            p, r = inputs(1, "OU25", "OVER", 2)
            m.append_jsonl(parent_path, [p])
            with mock.patch.object(m, "matrix_for", return_value={}):
                self.assertEqual(m.collect(now=T)["new_leg_evaluations"], 0)
            r["feature_asof"] = iso(1)
            with mock.patch.object(m, "matrix_for", return_value={1: r}):
                self.assertEqual(m.collect(now=T)["new_leg_evaluations"], 0)
            r["feature_asof"] = p["goal_state_asof"]
            with mock.patch.object(m, "matrix_for", return_value={1: r}):
                self.assertEqual(m.collect(now=T)["new_leg_evaluations"], 1)

    def test_settlement_requires_source_time_after_kickoff(self):
        with files() as (root, parent_path, outcomes):
            ps = []; matrix = {}
            for n in (1, 2):
                p, row = inputs(n, "OU25", "OVER", 1.55)
                ps.append(p); matrix[n] = row
            m.append_jsonl(parent_path, ps)
            with mock.patch.object(m, "matrix_for", return_value=matrix):
                self.assertEqual(m.collect(now=T)["new_expresses"], 1)
            for n in (1, 2):
                m.append_jsonl(outcomes, [{"match_id": n, "settlement_type": "FINISHED",
                                          "hit_selected": True,
                                          "settled_at": iso(20 if n == 1 else 30)}])
            # First source is six hours earlier than kickoff.
            self.assertEqual(m.settle(now=T + timedelta(hours=40))["new_settlements"], 0)
            self.assertFalse(m.SETTLEMENTS.exists())

    def test_settlement_success_and_report_with_bands(self):
        with files() as (root, parent_path, outcomes):
            ps, matrix = [], {}
            for n, (market, side, o) in enumerate((("1X2", "A", 1.40),
                                                    ("OU25", "OVER", 2.25)), 1):
                p, row = inputs(n, market, side, o)
                ps.append(p); matrix[n] = row
            m.append_jsonl(parent_path, ps)
            with mock.patch.object(m, "matrix_for", return_value=matrix):
                m.collect(now=T)
            self.assertEqual(len(m.jsonl(m.EXPRESSES)), 1)
            m.append_jsonl(outcomes, [{"match_id": n, "settlement_type": "FINISHED",
                                      "hit_selected": True, "settled_at": iso(27)} for n in (1, 2)])
            self.assertEqual(m.settle(now=T + timedelta(hours=30))["new_settlements"], 1)
            self.assertEqual(m.settle(now=T + timedelta(hours=30))["new_settlements"], 0)
            result, msg = m.report()
            self.assertEqual(result["eligible_by_market"], {"1X2": 1, "OU25": 1})
            self.assertEqual(result["price_bands"]["2.00-2.99"]["eligible"], 1)
            self.assertEqual(result["resolved"], 1)
            self.assertTrue(result["performance"]["total_profit_1u_stake"] > 0)
            self.assertIn("VALUE disabled", msg)


if __name__ == "__main__":
    unittest.main()
