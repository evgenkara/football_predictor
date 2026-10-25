"""All canonical full-time goal lines incl full 1X2, draws, DC, AH and refunds."""
import unittest
from datetime import datetime, timedelta, timezone

from predictions.services.model_arena import market_first_full_line_v1 as mf

NOW = datetime(2026, 10, 25, 12, tzinfo=timezone.utc)


def future(mid=1, shot_lambda=1.1):
    return {
        "match_id": mid, "kickoff": (NOW+timedelta(hours=2)).isoformat(),
        "decision_asof": (NOW-timedelta(minutes=15)).isoformat(),
        "shot_proxy": {"lambda_home": shot_lambda, "lambda_away": shot_lambda},
        "status": "FROZEN_RESEARCH_PREDICTION",
        "betting_allowed": False,
    }


def price(book, side="DRAW", odds=3.1, *, family="RESULT_1X2",
          line=None, scope="NONE", minute=5, mid=1):
    cap = NOW-timedelta(minutes=minute)
    return {
        "match_id": mid, "market_family": family, "selection": side,
        "line": line, "team_scope": scope, "decimal_odds": odds,
        "provider": "api_football", "bookmaker": book,
        "captured_at": cap, "source_updated_at": cap,
        "kickoff_at": NOW+timedelta(hours=2), "source_snapshot_key": "api_football:123",
    }


class MarketFirstFullLineTests(unittest.TestCase):
    def test_full_1x2_home_draw_away_and_only_price_discrepancy_first(self):
        lines = []
        for side, top, regular in (
                ("HOME", 3.0, 2.0), ("DRAW", 4.5, 3.1), ("AWAY", 3.0, 2.0)):
            lines += [price("alpha", side, top),
                      price("beta", side, regular),
                      price("gamma", side, regular)]
        results, errors = mf.evaluate(lines, [future()], now=NOW)
        selected = [r for r in results if r["research_candidate"]]
        self.assertEqual({r["selection"] for r in selected}, {"HOME", "DRAW", "AWAY"})
        self.assertTrue(all(r["odds_ge_2"] for r in selected))
        self.assertEqual(len({(r["market"], r["selection"]) for r in selected}), 3)
        self.assertGreater(errors["price_premium_below_threshold"], 0)

    def test_double_chance_all_selections(self):
        for side in ("HOME_DRAW", "DRAW_AWAY", "HOME_AWAY"):
            self.assertEqual(
                mf.profit("DOUBLE_CHANCE", side, None, "NONE", 1, 1, 2.1),
                1.1 if side != "HOME_AWAY" else -1.0,
            )

    def test_full_goal_totals_and_quarter_lines(self):
        def p(side, line, h, a):
            return mf.profit("TOTALS", side, line, "NONE", h, a, 2.2)
        self.assertAlmostEqual(p("OVER", 2.25, 2, 0), -.5)
        self.assertAlmostEqual(p("UNDER", 2.25, 2, 0), .6)
        self.assertEqual(p("OVER", 2.0, 1, 1), 0)
        self.assertAlmostEqual(p("OVER", 2.75, 3, 0), .6)
        self.assertAlmostEqual(p("UNDER", 2.75, 3, 0), -.5)
        self.assertAlmostEqual(p("UNDER", 0.5, 0, 0), 1.2)
        with self.assertRaisesRegex(ValueError, "quarter-line"):
            p("OVER", 2.3, 3, 0)

    def test_btts_and_team_totals(self):
        self.assertAlmostEqual(
            mf.profit("BTTS", "YES", None, "NONE", 1, 1, 2.1), 1.1)
        self.assertAlmostEqual(
            mf.profit("BTTS", "NO", None, "NONE", 1, 1, 2.1), -1)
        self.assertAlmostEqual(
            mf.profit("TEAM_TOTAL", "OVER", 1.5, "HOME", 2, 1, 2.1), 1.1)
        self.assertAlmostEqual(
            mf.profit("TEAM_TOTAL", "UNDER", 1.5, "AWAY", 2, 1, 2.1), 1.1)

    def test_m18_home_axis_asian_handicap_and_dnb(self):
        self.assertAlmostEqual(
            mf.profit("ASIAN_HANDICAP", "HOME", 0.0, "NONE", 1, 1, 2.1), 0)
        self.assertAlmostEqual(
            mf.profit("ASIAN_HANDICAP", "AWAY", -1.25, "NONE", 1, 0, 2.1), .55)
        self.assertAlmostEqual(
            mf.profit("ASIAN_HANDICAP", "HOME", -1.25, "NONE", 1, 0, 2.1), -.5)
        e = mf.expected_profit("ASIAN_HANDICAP", price(
            "alpha", "HOME", 2.1, family="ASIAN_HANDICAP", line=0),
            lambda_home=1.4, lambda_away=1.0)
        self.assertTrue(-1 < e < 2)

    def test_all_markets_scored_using_same_one_frozen_goal_pair(self):
        lines = [
            ("RESULT_1X2", "DRAW", None, "NONE"),
            ("DOUBLE_CHANCE", "HOME_DRAW", None, "NONE"),
            ("BTTS", "YES", None, "NONE"),
            ("TOTALS", "OVER", 2.5, "NONE"),
            ("TOTALS", "UNDER", 2.25, "NONE"),
            ("TEAM_TOTAL", "OVER", 1.5, "HOME"),
            ("ASIAN_HANDICAP", "AWAY", -0.25, "NONE"),
        ]
        allquotes = []
        for family, side, line, scope in lines:
            allquotes.extend([
                price("alpha", side, 4.5, family=family, line=line, scope=scope),
                price("beta", side, 2.1, family=family, line=line, scope=scope),
                price("gamma", side, 2.1, family=family, line=line, scope=scope),
            ])
        rows, _ = mf.evaluate(allquotes, [future()], now=NOW)
        best = [r for r in rows if r["research_candidate"]]
        self.assertEqual(len(best), len(lines))
        self.assertEqual({r["market"] for r in best}, {x[0] for x in lines})

    def test_stale_missing_bookmaker_reference_and_disallowed_market(self):
        lines = [
            price("a", odds=4.0),
            price("b", minute=500),
            price("c", minute=500),
            price("d", family="CORNERS_TOTAL", side="OVER", line=9.5),
        ]
        rows, issues = mf.evaluate(lines, [future()], now=NOW)
        self.assertEqual(rows, [])
        self.assertGreater(issues["stale_or_noncausal_quote"], 0)
        self.assertGreater(issues["unscored_market_family"], 0)
        self.assertGreater(issues["missing_synced_market_reference"], 0)

    def test_retired_oddspapi_rows_are_not_price_references(self):
        old = price("alpha", "DRAW", 4.8)
        old["provider"] = "oddspapi"
        quotes = [old, price("beta", "DRAW", 3.0),
                  price("gamma", "DRAW", 3.0)]
        selected, issues = mf.evaluate(quotes, [future()], now=NOW)
        self.assertEqual(issues["retired_provider"], 1)
        self.assertEqual(selected, [])

    def test_model_and_quote_future_leakage_rejected(self):
        untrusted = {**future(), "decision_asof": (NOW+timedelta(hours=1)).isoformat()}
        rows, why = mf.evaluate([price("a"), price("b"), price("c")],
                                [untrusted], now=NOW)
        self.assertTrue(all(x["model_ev"] is None for x in rows))
        self.assertEqual(why["invalid_or_expired_forecast"], 1)
        with self.assertRaisesRegex(ValueError, "duplicate frozen"):
            mf.evaluate([], [future(), future()], now=NOW)
        untrusted = {**future(), "betting_allowed": True}
        rows, _ = mf.evaluate([price("a"), price("b"), price("c")],
                               [untrusted], now=NOW)
        self.assertTrue(all(x["model_ev"] is None for x in rows))

    def test_candidate_requires_both_market_price_premium_and_model_ev(self):
        rows, _ = mf.evaluate([
            price("a", "DRAW", 4.2), price("b", "DRAW", 4.2), price("c", "DRAW", 4.2),
        ], [future()], now=NOW)
        self.assertFalse(any(x["research_candidate"] for x in rows))
        good, _ = mf.evaluate([
            price("a", "DRAW", 4.2), price("b", "DRAW", 3.1), price("c", "DRAW", 3.1),
        ], [future()], now=NOW)
        self.assertTrue(any(x["research_candidate"] for x in good))
        self.assertTrue(all(x["status"] == "UNVERIFIED_PRICE_DISCREPANCY" for x in good))

    def test_price_first_without_any_model_even_on_draw_home_away(self):
        q = []
        for side in ("HOME", "DRAW", "AWAY"):
            q += [price("a", side, 4.0), price("b", side, 3.0),
                  price("c", side, 3.0)]
        rows, reasons = mf.evaluate(q, [], now=NOW)
        good = [r for r in rows if r["price_candidate"]]
        self.assertEqual({r["selection"] for r in good}, {"HOME", "DRAW", "AWAY"})
        self.assertTrue(all(r["model_ev"] is None and
                            not r["research_candidate"] for r in good))
        self.assertEqual(reasons["price_candidate_without_frozen_model"], 3)

    def test_no_provider_source_timestamp_marked_unverified(self):
        quotes = [price("a", "DRAW", 4.2), price("b", "DRAW", 3.0),
                  price("c", "DRAW", 3.0)]
        for q in quotes:
            q["source_updated_at"] = None
        rows, reasons = mf.evaluate(quotes, [], now=NOW)
        price_candidates = [q for q in rows if q["price_candidate"]]
        self.assertEqual(len(price_candidates), 1)
        self.assertEqual(price_candidates[0]["source_freshness"],
                         "RECEIPT_ONLY_SOURCE_TIME_UNKNOWN")
        self.assertEqual(reasons["source_time_not_stored"], 3)
        for q in quotes:
            q["source_snapshot_key"] = None
        rows, reasons = mf.evaluate(quotes, [], now=NOW)
        self.assertEqual(rows, [])
        self.assertEqual(reasons["unverifiable_source_time_or_receipt"], 3)

    def test_never_evaluate_after_kickoff_without_a_model(self):
        late = {**price("a"), "kickoff_at": NOW-timedelta(minutes=1)}
        other = [price("b"), price("c")]
        rows, why = mf.evaluate([late]+other, [], now=NOW)
        self.assertEqual(rows, [])
        self.assertGreater(why["stale_or_noncausal_quote"], 0)

    def test_unique_best_price_opportunity_once_per_actual_selection(self):
        # One outcome offered by many books is one research idea, not N bets.
        quotes = []
        for book, draw in (
            ("alpha", 3.85), ("beta", 3.85), ("gamma", 3.85),
            ("delta", 3.45), ("epsilon", 3.45),
        ):
            quotes.extend([
                price(book, "HOME", 2.2),
                price(book, "DRAW", draw),
                price(book, "AWAY", 3.2),
            ])
        results, _ = mf.evaluate(quotes, [], now=NOW)
        all_candidates = [r for r in results if r["price_candidate"]]
        best = mf.unique_best_price_opportunities(results)
        self.assertEqual(len(all_candidates), 3)
        self.assertEqual(len(best), 1)
        self.assertEqual(best[0]["selection"], "DRAW")
        self.assertAlmostEqual(best[0]["odds"], 3.85)
        self.assertEqual(best[0]["qualifying_bookmaker_offers"], 3)
        self.assertIsNone(best[0]["model_ev"])

    def test_distinct_match_and_selection_groups_must_not_merge(self):
        def offer(match_id, side, book, value):
            return price(book, side, value, mid=match_id)
        rows = []
        for mid in (42, 43):
            for selection in ("HOME", "DRAW", "AWAY"):
                for book, v in (("best", 4.5), ("book1", 3.0), ("book2", 3.0)):
                    rows.append(offer(mid, selection, book, v))
        results, _ = mf.evaluate(rows, [future(mid=42),future(mid=43)], now=NOW)
        unique = mf.unique_best_price_opportunities(results)
        self.assertEqual(len(unique), 6)
        self.assertEqual(len({r["match_id"] for r in unique}), 2)
        self.assertEqual(
            {r["selection"] for r in unique}, {"HOME", "DRAW", "AWAY"}
        )

    def test_best_price_over_highest_percentage_and_latest_tie(self):
        from copy import deepcopy
        base = {
            "match_id": 3, "market": "RESULT_1X2", "selection": "DRAW",
            "team_scope": "NONE", "line": None, "price_candidate": True,
            "price_premium": .10, "odds": 3.8, "bookmaker": "a",
            "quote_captured_at": "2026-10-25T08:00:00+00:00",
        }
        high_premium = {**base, "price_premium": .12, "odds": 3.7,
                        "bookmaker": "b"}
        newer_tied = {**base, "quote_captured_at":"2026-10-25T08:15:00+00:00",
                      "bookmaker":"c"}
        lower = {**base, "price_premium": .01, "price_candidate": False,
                 "odds": 9.9, "bookmaker":"d"}
        unique = mf.unique_best_price_opportunities(
            [base, high_premium, newer_tied, lower])
        self.assertEqual(len(unique), 1)
        self.assertEqual(unique[0]["bookmaker"], "c")
        self.assertEqual(unique[0]["qualifying_bookmaker_offers"], 3)

    def test_1x2_quote_contract_unknown_selection_must_fail_closed(self):
        rows, errors = mf.evaluate([
            price("a", "H", 3.1), price("b", "DRAW", 3.1),
            price("c", "DRAW", 3.1),
        ], [future()], now=NOW)
        self.assertEqual(errors["bad_market_contract"], 1)
        self.assertTrue(all(x["selection"] != "H" for x in rows))


if __name__ == "__main__":
    unittest.main()
