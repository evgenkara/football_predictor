"""No-vig market reference strict other-book, complete-receipt, 1X2/DC/AH semantics."""
import unittest
from datetime import timedelta

from predictions.services.model_arena import market_first_full_line_v1 as market
from predictions.test_market_first_full_line_v1 import NOW, price


def one_x_two_book(book, draw=3.3, home=2.1, away=3.5, *, captured_minute=5):
    return [
        price(book, "HOME", home, minute=captured_minute),
        price(book, "DRAW", draw, minute=captured_minute),
        price(book, "AWAY", away, minute=captured_minute),
    ]


def normal_1x2():
    q = one_x_two_book("selected", draw=4.0, home=1.95, away=3.1)
    for book in ("book_a", "book_b", "book_c", "book_d"):
        q += one_x_two_book(book)
    return q


class NoVigReferenceTests(unittest.TestCase):
    def test_single_best_book_draw_vs_complete_other_1x2_lines(self):
        rows, reasons = market.evaluate(normal_1x2(), [], now=NOW)
        best = market.unique_best_price_opportunities(rows)
        draw = next(r for r in best if r["selection"] == "DRAW")
        self.assertEqual(draw["bookmaker"], "selected")
        self.assertEqual(draw["reference_status"], "MARKET_REFERENCE_ONLY")
        self.assertEqual(draw["reference_books"], 4)
        self.assertGreater(draw["market_reference_min_ev"], .015)
        self.assertTrue(draw["market_value_candidate"])
        self.assertTrue(.25 < draw["market_reference_probability"] < .32)
        self.assertIsNone(draw["model_ev"])

    def test_optimistic_single_book_excluded_from_fair_estimation(self):
        rows, _ = market.evaluate(normal_1x2(), [], now=NOW)
        draw = next(r for r in market.unique_best_price_opportunities(rows)
                    if r["selection"] == "DRAW")
        implied_other = (1/3.3) / (1/2.1 + 1/3.3 + 1/3.5)
        self.assertAlmostEqual(draw["market_reference_probability"], implied_other)
        self.assertAlmostEqual(draw["market_reference_ev"], 4.0*implied_other - 1)

    def test_price_premium_alone_not_market_value(self):
        quotes = [*one_x_two_book("selected", draw=3.6, home=2.1, away=3.2)]
        for book in ("book_a", "book_b", "book_c"):
            quotes += one_x_two_book(book)
        rows, _ = market.evaluate(quotes, [], now=NOW)
        draw = next(r for r in market.unique_best_price_opportunities(rows)
                    if r["selection"] == "DRAW")
        self.assertTrue(draw["price_candidate"])
        self.assertGreater(draw["price_premium"], .025)
        self.assertFalse(draw["market_value_candidate"])
        self.assertLess(draw["market_reference_ev"], .04)

    def test_double_chance_uses_other_book_1x2_not_dc_no_vig(self):
        quotes = normal_1x2()
        # Complete DC groups for the same bookmakers, different market.
        for book, double in (("selected", 1.75),
                             ("book_a", 1.5), ("book_b", 1.5),
                             ("book_c", 1.5), ("book_d", 1.5)):
            quotes.extend([
                price(book, "HOME_DRAW", double, family="DOUBLE_CHANCE"),
                price(book, "DRAW_AWAY", 1.7, family="DOUBLE_CHANCE"),
                price(book, "HOME_AWAY", 1.45, family="DOUBLE_CHANCE"),
            ])
        rows, _ = market.evaluate(quotes, [], now=NOW)
        best = market.unique_best_price_opportunities(rows)
        target = next(r for r in best if r["market"] == "DOUBLE_CHANCE"
                      and r["selection"] == "HOME_DRAW")
        self.assertEqual(target["reference_status"], "MARKET_REFERENCE_ONLY")
        self.assertEqual(target["reference_books"], 4)
        self.assertTrue(target["market_reference_probability"] > .7)
        self.assertTrue(target["market_value_candidate"])

    def test_asian_small_line_exact_m18_payout_in_reference(self):
        quotes = normal_1x2()
        for book, odds in (("selected", 2.0), ("book_a", 1.7),
                           ("book_b", 1.7), ("book_c", 1.7),
                           ("book_d", 1.7)):
            quotes.extend([
                price(book, "HOME", odds, family="ASIAN_HANDICAP", line=.25),
                price(book, "AWAY", 2.4, family="ASIAN_HANDICAP", line=.25),
            ])
        rows, _ = market.evaluate(quotes, [], now=NOW)
        item = next(r for r in market.unique_best_price_opportunities(rows)
                    if r["market"] == "ASIAN_HANDICAP" and r["selection"] == "HOME")
        self.assertEqual(item["reference_status"], "MARKET_REFERENCE_ONLY")
        self.assertIsNone(item["market_reference_probability"])
        self.assertGreater(item["market_reference_ev"], .1)

    def test_quarter_and_integer_total_not_ev_from_binary_complement(self):
        quotes = normal_1x2()
        for book, odds in (("selected", 2.2), ("book_a", 1.9),
                           ("book_b", 1.9), ("book_c", 1.9)):
            quotes += [
                price(book, "OVER", odds, family="TOTALS", line=2.25),
                price(book, "UNDER", 1.9, family="TOTALS", line=2.25),
            ]
        rows, _ = market.evaluate(quotes, [], now=NOW)
        item = next(r for r in market.unique_best_price_opportunities(rows)
                    if r["market"] == "TOTALS" and r["selection"] == "OVER")
        self.assertEqual(item["reference_status"], "REQUIRES_SCORE_DISTRIBUTION")
        self.assertFalse(item["market_value_candidate"])

    def test_missing_bookmaker_full_market_rejects_reference(self):
        quotes = normal_1x2()
        for q in quotes:
            if q["bookmaker"] == "book_d" and q["selection"] == "HOME":
                q["source_snapshot_key"] = "api_football:modified_receipt"
            if q["bookmaker"] == "book_c" and q["selection"] == "DRAW":
                q["captured_at"] -= timedelta(minutes=45)
        rows, _ = market.evaluate(quotes, [], now=NOW)
        draw = next(r for r in market.unique_best_price_opportunities(rows)
                    if r["selection"] == "DRAW")
        self.assertEqual(draw["reference_status"],
                         "INSUFFICIENT_INDEPENDENT_COMPLETE_BOOKS")
        self.assertEqual(draw["reference_books"], 2)
        self.assertFalse(draw["market_value_candidate"])

    def test_alias_bookmaker_does_not_count_as_independent(self):
        quotes = one_x_two_book("selected", draw=4.0)
        for book in ("betfair_ex", "betfair_ex_eu", "book_d"):
            quotes += one_x_two_book(book)
        rows, _ = market.evaluate(quotes, [], now=NOW)
        item = next(r for r in market.unique_best_price_opportunities(rows)
                    if r["selection"] == "DRAW")
        self.assertEqual(item["reference_books"], 2)
        self.assertFalse(item["market_value_candidate"])

    def test_half_goal_total_no_vig_from_other_complete_line(self):
        quotes = normal_1x2()
        for book, over in (("selected", 2.4), ("book_a", 2.0),
                           ("book_b", 2.0), ("book_c", 2.0), ("book_d", 2.0)):
            quotes.extend([
                price(book, "OVER", over, family="TOTALS", line=2.5),
                price(book, "UNDER", 1.9, family="TOTALS", line=2.5),
            ])
        rows, _ = market.evaluate(quotes, [], now=NOW)
        item = next(r for r in market.unique_best_price_opportunities(rows)
                    if r["market"] == "TOTALS" and r["selection"] == "OVER")
        fair = (1/2.0)/(1/2.0 + 1/1.9)
        self.assertAlmostEqual(item["market_reference_ev"], 2.4*fair-1)
        self.assertEqual(item["reference_books"], 4)


if __name__ == "__main__":
    unittest.main()
