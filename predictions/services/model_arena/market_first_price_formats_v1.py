"""Provider-specific odds price semantics, without any network or ORM I/O.

PropLine /odds 'price' is AMERICAN, while 'price_decimal' is decimal.
The Odds API 'price' is already DECIMAL. Never infer price format
from magnitude across unknown providers. Preserve RAW and traceable source.
"""
from __future__ import annotations
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

SCHEMA_VERSION = "provider_specific_price_v1"
CENT = Decimal("0.0001")


def decimal_number(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        result = Decimal(str(value))
    except (ValueError, TypeError, InvalidOperation):
        return None
    return result if result.is_finite() else None


def american_to_decimal(value):
    """American +/-100 or larger, including exceptional fractional US prices."""
    price = decimal_number(value)
    if price is None or abs(price) < 100:
        return None
    if price > 0:
        result = Decimal(1) + price / Decimal(100)
    else:
        result = Decimal(1) + Decimal(100) / abs(price)
    return result.quantize(CENT, rounding=ROUND_HALF_UP)


def decimal_price(value):
    value = decimal_number(value)
    if value is None or value < Decimal("1.001") or value > Decimal(999):
        return None
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def normalized_odds(provider, outcome):
    """Fail-closed on an explicit mismatch in US odds and price_decimal."""
    if not isinstance(outcome, dict):
        return None
    if str(provider).strip().lower() == "propline":
        american = american_to_decimal(outcome.get("price"))
        reported = decimal_price(outcome.get("price_decimal"))
        # Check disagreement >2 cents; rounding from sources may vary.
        if american is not None and reported is not None and abs(american-reported) > Decimal(".02"):
            return None
        return reported if reported is not None else american
    if str(provider).strip().lower() == "the_odds_api":
        return decimal_price(outcome.get("price"))
    return None


def legacy_canonical_odds(provider, stored, source_snapshot_key):
    """Correct old PropLine FREE_SHADOW rows in memory only.

    Old materializer incorrectly inserted ONLY American prices >1 into
    decimal_odds, dropping all negative American prices. Recovered rows
    MUST still pass complete single-book market margin validation.
    """
    provider = str(provider).strip().lower()
    if provider != "propline":
        return decimal_price(stored)
    if not str(source_snapshot_key or "").startswith("propline:"):
        return None
    return american_to_decimal(stored)


def complete_bookmaker_margin(odds):
    """Reasonable same-book de-vig overround; gross format error guard.

    Includes thin genuine underrounds with narrow tolerance. Deliberately
    fails closed on hundreds-as-decimals, extremely bad prices, synthetic
    market prices, or mispaired outcomes.
    """
    values = [decimal_price(v) for v in odds]
    if not values or any(v is None for v in values):
        return False
    margin = sum(1 / float(v) for v in values)
    return .95 <= margin <= 1.40
