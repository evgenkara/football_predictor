"""Strict read-only market-anchored fair-probability *reference*.

One de-vigged complete synchronized 90-min bookmaker market per independent
bookmaker. The selected bookmaker is excluded. This is NOT calibrated model
truth, an executable sportsbook quote, or a guaranteed betting edge.

Direct binary markets: BTTS, half-goal match/team totals. Three-way: 1X2.
For DC & AH 0/0.25/0.50 HOME-axis lines use a complete other-book 1X2
vector. Integer/quarter totals and large AH lines need a score distribution:
return NOT_ESTIMABLE rather than misrepresent push/half outcomes.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from math import isfinite
from statistics import median

from .asian_handicap_m18 import settle_asian_handicap

MIN_INDEPENDENT_BOOKS = 3
MAX_BOOK_SYNC_SECONDS = 30 * 60
MIN_REFERENCE_EV = 0.04
MIN_CONSERVATIVE_EV = 0.015
SELECTIONS = {
    "RESULT_1X2": ("HOME", "DRAW", "AWAY"),
    "BTTS": ("YES", "NO"),
    "TOTALS": ("OVER", "UNDER"),
    "TEAM_TOTAL": ("OVER", "UNDER"),
}
DC_OUTCOMES = {
    "HOME_DRAW": ("HOME", "DRAW"),
    "DRAW_AWAY": ("DRAW", "AWAY"),
    "HOME_AWAY": ("HOME", "AWAY"),
}
# Known duplicate regional copies of the same operator. This is a
# conservative grouping, not a claim that all other named brands are independent.
ALIASES = {
    "betfair_ex_eu": "betfair_ex",
    "betfair_ex_uk": "betfair_ex",
    "smarkets_eu": "smarkets",
}


def operator(book):
    value = str(book or "").casefold().strip()
    return ALIASES.get(value, value)


def half_goal_line(line):
    if line is None:
        return False
    n = float(line)
    return isfinite(n) and n >= 0 and abs(n * 2 - round(n * 2)) < 1e-8 and round(n * 2) % 2 == 1


def build_full_vectors(clean):
    """Complete same-receipt bookmaker vectors from already validated quotes."""
    grouped = defaultdict(dict)
    invalid = set()
    for key, books in clean.items():
        mid, market, line, scope, selection = key
        required = SELECTIONS.get(market)
        if required is None:
            continue
        for book, quote in books.items():
            received = quote.get("captured_at")
            if not isinstance(received, datetime):
                continue
            group_key = (
                mid, market, line, scope, operator(book), book,
                quote.get("provider"),
                quote.get("source_snapshot_key"),
                received, quote.get("kickoff_at"),
            )
            old = grouped[group_key].get(selection)
            price = float(quote["decimal_odds"])
            if old is not None and abs(old-price) > 1e-9:
                invalid.add(group_key)
            grouped[group_key][selection] = price
    vectors = []
    for key, prices in grouped.items():
        if key in invalid:
            continue
        mid, market, line, scope, owner, book, provider, receipt, captured, kickoff = key
        if set(prices) != set(SELECTIONS[market]):
            continue
        implied = {x: 1 / p for x, p in prices.items()}
        overround = sum(implied.values())
        if not .95 <= overround <= 1.40:
            continue
        vectors.append({
            "match_id": mid, "market": market, "line": line, "scope": scope,
            "operator": owner, "bookmaker": book, "provider": provider,
            "receipt": receipt, "captured_at": captured, "kickoff": kickoff,
            "fair": {x: implied[x] / overround for x in prices},
            "overround": overround,
        })
    return vectors


def reference_for(chosen, vectors):
    """Conservative other-book consensus for one best bookmaker price."""
    family = chosen["market"]
    if family in ("DOUBLE_CHANCE", "ASIAN_HANDICAP"):
        other_market, ref_line, scope = "RESULT_1X2", None, "NONE"
    elif family in SELECTIONS:
        other_market, ref_line, scope = family, chosen["line"], chosen["team_scope"]
    else:
        return {"reference_status": "UNSUPPORTED_MARKET"}
    if family in ("TOTALS", "TEAM_TOTAL") and not half_goal_line(chosen["line"]):
        return {"reference_status": "REQUIRES_SCORE_DISTRIBUTION"}
    if family == "ASIAN_HANDICAP":
        if chosen["line"] is None or abs(float(chosen["line"])) > .5:
            return {"reference_status": "REQUIRES_SCORE_DISTRIBUTION"}

    chosen_at = datetime.fromisoformat(chosen["quote_captured_at"])
    kickoff = datetime.fromisoformat(chosen["kickoff"])
    target_operator = operator(chosen["bookmaker"])
    latest = {}
    for vector in vectors:
        if (vector["match_id"] != chosen["match_id"]
                or vector["market"] != other_market
                or vector["line"] != ref_line
                or vector["scope"] != scope
                or vector["kickoff"] != kickoff
                or vector["operator"] == target_operator
                or abs((vector["captured_at"]-chosen_at).total_seconds()) >
                MAX_BOOK_SYNC_SECONDS):
            continue
        prev = latest.get(vector["operator"])
        if prev is None or vector["captured_at"] > prev["captured_at"]:
            latest[vector["operator"]] = vector
    n = len(latest)
    if n < MIN_INDEPENDENT_BOOKS:
        return {
            "reference_status": "INSUFFICIENT_INDEPENDENT_COMPLETE_BOOKS",
            "reference_books": n,
        }

    price = float(chosen["odds"])
    selection = chosen["selection"]
    evs, probs = [], []
    for vector in latest.values():
        p = vector["fair"]
        if family in ("RESULT_1X2", "BTTS", "TOTALS", "TEAM_TOTAL"):
            if selection not in p:
                return {"reference_status": "INVALID_SELECTION"}
            probability = p[selection]
            ev = price*probability-1
            probs.append(probability)
        elif family == "DOUBLE_CHANCE":
            outcomes = DC_OUTCOMES.get(selection)
            if outcomes is None:
                return {"reference_status": "INVALID_SELECTION"}
            probability = sum(p[o] for o in outcomes)
            ev = price*probability-1
            probs.append(probability)
        else:
            # For |AH HOME-axis line|<=0.5, the payout depends ONLY on
            # H/D/A, never on the size of the winning goal difference.
            # Settlement is M18, no independently invented AH semantics.
            ev = sum(
                p[result] * settle_asian_handicap(
                    side=selection, provider_line=float(chosen["line"]),
                    home_goals=h, away_goals=a, decimal_odds=price
                ).profit_units
                for result, h, a in (
                    ("HOME", 1, 0), ("DRAW", 0, 0), ("AWAY", 0, 1))
            )
        evs.append(ev)
    middle = median(evs)
    floor = min(evs)
    return {
        "reference_status": "MARKET_REFERENCE_ONLY",
        "reference_books": n,
        "market_reference_probability": median(probs) if probs else None,
        "market_reference_ev": middle,
        "market_reference_min_ev": floor,
        "market_reference_consistent": (
            middle >= MIN_REFERENCE_EV and floor >= MIN_CONSERVATIVE_EV
        ),
    }
