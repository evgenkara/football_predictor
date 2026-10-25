"""PropLine US odds conversion and coherent historical free-feed groups."""
import unittest
from decimal import Decimal

from predictions.services.model_arena.market_first_price_formats_v1 import (
    normalized_odds, american_to_decimal, decimal_price,
    legacy_canonical_odds, complete_bookmaker_margin,
)
from predictions.services.model_arena.market_first_full_line_v1 import (
    evaluate, safe_decimal_quote, verified_free_groups,
)
from predictions.test_market_first_full_line_v1 import price, future, NOW


def quote(book, side, us_price, *, provider="propline", snapshot=1, marked=False):
    q = price(book, side, float(us_price))
    q["provider"] = provider
    q["source_snapshot_key"] = f"{provider}:{snapshot}"
    q["source_provenance"] = (
        {"odds_price_semantics": "DECIMAL_PROPLINE_AMERICAN_V1"}
        if marked else {})
    return q


class PriceSemanticTests(unittest.TestCase):
    def test_provider_contract_positive_and_negative_american(self):
        self.assertEqual(american_to_decimal(285), Decimal("3.8500"))
        self.assertEqual(american_to_decimal(-115), Decimal("1.8696"))
        self.assertEqual(normalized_odds(
            "propline", {"price": 285, "price_decimal": 3.85}), Decimal("3.8500"))
        self.assertEqual(normalized_odds(
            "propline", {"price": -115, "price_decimal": 1.87}), Decimal("1.8700"))
        self.assertEqual(normalized_odds(
            "the_odds_api", {"price": 2.65}), Decimal("2.6500"))
        self.assertIsNone(normalized_odds(
            "propline", {"price": 285, "price_decimal": 2.85}))
        self.assertIsNone(normalized_odds(
            "propline", {"price": 0, "price_decimal": None}))
        self.assertIsNone(normalized_odds("unverified_feed", {"price": 250}))

    def test_legacy_recovery_without_touching_persisted_decimal(self):
        old = quote("a", "HOME", 115)
        self.assertEqual(safe_decimal_quote(old), 2.15)
        corrected = quote("a", "HOME", 2.15, marked=True)
        self.assertEqual(safe_decimal_quote(corrected), 2.15)
        self.assertEqual(float(legacy_canonical_odds(
            "propline", 245, "propline:10")), 3.45)
        self.assertIsNone(legacy_canonical_odds("propline", 245, "api_football:10"))
        self.assertIsNone(decimal_price(-115))

    def test_honest_price_first_with_legacy_american_full_1x2(self):
        old = []
        for book, prices in (
            ("alpha", {"HOME": 115, "DRAW": 230, "AWAY": 285}),
            ("beta", {"HOME": 115, "DRAW": 230, "AWAY": 245}),
            ("gamma", {"HOME": 115, "DRAW": 230, "AWAY": 245}),
        ):
            old += [quote(book, side, us, snapshot=5)
                    for side, us in prices.items()]
        original = [q["decimal_odds"] for q in old]
        allowed, rejected = verified_free_groups(old)
        self.assertEqual(len(allowed), 3)
        self.assertEqual(rejected, {})
        results, why = evaluate(old, [], now=NOW)
        good = [r for r in results if r["price_candidate"]]
        self.assertEqual(len(good), 1)
        self.assertEqual(good[0]["selection"], "AWAY")
        self.assertEqual(good[0]["odds"], 3.85)
        self.assertEqual(good[0]["market_reference_odds"], 3.45)
        self.assertIsNone(good[0]["model_ev"])
        self.assertEqual([q["decimal_odds"] for q in old], original)

    def test_partial_and_unreasonable_market_margins_fail_closed(self):
        base = [quote("alpha", x, p) for x,p in (
            ("HOME",115),("DRAW",230),("AWAY",245))]
        base += [quote("beta", "AWAY", 285), quote("gamma", "AWAY", 245)]
        allowed, why = verified_free_groups(base)
        self.assertEqual(len(allowed), 1)
        self.assertEqual(why["incomplete_or_conflicting_free_market"], 2)
        rows, issues = evaluate(base, [], now=NOW)
        self.assertEqual(rows, [])
        self.assertGreater(issues["free_market_not_coherent"], 0)
        malformed = [quote("alpha", x, p) for x,p in (
            ("HOME",2000),("DRAW",2000),("AWAY",2000))]
        accepted, issues = verified_free_groups(malformed)
        self.assertEqual(accepted, set())
        self.assertEqual(issues["implausible_free_market_margin"], 1)

    def test_new_marked_prices_not_converted_twice(self):
        quotes = []
        for book, away in (("alpha",3.85),("beta",3.45),("gamma",3.45)):
            quotes.extend([
                quote(book, "HOME", 2.15, marked=True),
                quote(book, "DRAW", 3.30, marked=True),
                quote(book, "AWAY", away, marked=True),
            ])
        accepted, why = verified_free_groups(quotes)
        self.assertEqual(len(accepted), 3)
        rows, why = evaluate(quotes, [], now=NOW)
        self.assertEqual(len([r for r in rows if r["price_candidate"]]),1)
        self.assertEqual([r for r in rows if r["price_candidate"]][0]["odds"],3.85)


if __name__=="__main__":
    unittest.main()
