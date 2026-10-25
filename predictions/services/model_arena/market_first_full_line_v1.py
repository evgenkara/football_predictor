"""Market-first full-time goals scanner: price discovery before model EV.

Price discrepancies work without a model. A previously frozen independent
model may add a *provisional* EV, never a betting signal.

Settlements: 1X2, double chance, both teams score, all quarter totals,
Asian handicap (M18 HOME-axis provider semantics), and team goal totals.
Corners and cards need separate count models and are explicitly unscored.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone
from math import exp, isfinite
from statistics import median

from .asian_handicap_m18 import settle_asian_handicap
from .market_first_novig_reference_v1 import build_full_vectors, reference_for
from .market_first_price_formats_v1 import (
    decimal_price, legacy_canonical_odds, complete_bookmaker_margin,
)

SUPPORTED = frozenset((
    "RESULT_1X2", "DOUBLE_CHANCE", "BTTS", "TOTALS",
    "ASIAN_HANDICAP", "TEAM_TOTAL",
))
UNSUPPORTED_GOALS = frozenset((
    "CORNERS_TOTAL", "CORNERS_TEAM_TOTAL", "CORNERS_1X2",
    "CORNERS_ASIAN_HANDICAP", "YELLOW_CARDS_TOTAL",
    "YELLOW_CARDS_TEAM_TOTAL", "YELLOW_CARDS_1X2",
    "YELLOW_CARDS_ASIAN_HANDICAP",
))
SIDES = {
    "RESULT_1X2": {"HOME", "DRAW", "AWAY"},
    "DOUBLE_CHANCE": {"HOME_DRAW", "DRAW_AWAY", "HOME_AWAY"},
    "BTTS": {"YES", "NO"},
    "TOTALS": {"OVER", "UNDER"},
    "TEAM_TOTAL": {"OVER", "UNDER"},
    "ASIAN_HANDICAP": {"HOME", "AWAY"},
}
MIN_OTHER_BOOKS = 2
MIN_PRICE_PREMIUM = .025
MIN_MODEL_EV = .035
QUOTE_MAX_AGE_SECONDS = 6 * 3600
BOOK_SYNC_SECONDS = 30 * 60
MAX_SCORE_GOALS = 19


def aware(value):
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime) or value.tzinfo is None:
        return None
    return value.astimezone(timezone.utc)


def quarter_line(line):
    if line is None or isinstance(line, bool):
        raise ValueError("missing quarter line")
    value = float(line)
    if not isfinite(value) or abs(value) > 20 or abs(value * 4 - round(value * 4)) > 1e-8:
        raise ValueError("invalid quarter-line")
    return round(value * 4) / 4


def split(line):
    q = round(quarter_line(line) * 4)
    return (q / 4,) if q % 2 == 0 else ((q - 1) / 4, (q + 1) / 4)


def basic_profit(win, odds):
    return odds - 1.0 if win else -1.0


def total_profit(count, line, side, odds):
    line = quarter_line(line)
    if line < 0:
        raise ValueError("invalid negative goal total")
    parts = split(line)
    def partial(target):
        if abs(count - target) <= 1e-9:
            return 0.0
        return basic_profit(count > target if side == "OVER" else count < target, odds)
    return sum(partial(value) for value in parts) / len(parts)


def profit(family, selection, line, scope, home, away, odds):
    """Unit-stake settlement for every supported outcome, including refunds."""
    if family not in SUPPORTED:
        raise ValueError("unsupported market family")
    if selection not in SIDES[family]:
        raise ValueError("invalid market selection")
    if not (isfinite(odds) and odds > 1 and
            isinstance(home, int) and isinstance(away, int) and
            0 <= home <= MAX_SCORE_GOALS and 0 <= away <= MAX_SCORE_GOALS):
        raise ValueError("bad odds or score")
    if family == "RESULT_1X2":
        label = "HOME" if home > away else "DRAW" if home == away else "AWAY"
        return basic_profit(label == selection, odds)
    if family == "DOUBLE_CHANCE":
        outcomes = {
            "HOME_DRAW": home >= away,
            "DRAW_AWAY": away >= home,
            "HOME_AWAY": home != away,
        }
        return basic_profit(outcomes[selection], odds)
    if family == "BTTS":
        both = home > 0 and away > 0
        return basic_profit(both if selection == "YES" else not both, odds)
    if family == "TOTALS":
        if scope != "NONE":
            raise ValueError("full match total must have NONE scope")
        return total_profit(home + away, line, selection, odds)
    if family == "TEAM_TOTAL":
        if scope not in ("HOME", "AWAY"):
            raise ValueError("team total needs exact team scope")
        return total_profit(home if scope == "HOME" else away, line, selection, odds)
    if family == "ASIAN_HANDICAP":
        if scope != "NONE":
            raise ValueError("AH HOME-axis must have NONE scope")
        return settle_asian_handicap(
            side=selection, provider_line=quarter_line(line),
            home_goals=home, away_goals=away, decimal_odds=odds,
        ).profit_units
    raise AssertionError(family)


def poisson(lam):
    if not isfinite(lam) or not .05 <= lam <= 6.0:
        raise ValueError("invalid pre-frozen lambda")
    values = [exp(-lam)]
    for goals in range(1, MAX_SCORE_GOALS + 1):
        values.append(values[-1] * lam / goals)
    z = sum(values)
    return tuple(v / z for v in values)


def expected_profit(market, quote, *, lambda_home, lambda_away):
    """Exactly integrate unit profit over the frozen full-score distribution."""
    hp, ap = poisson(lambda_home), poisson(lambda_away)
    return sum(ph * pa * profit(
        market, quote["selection"], quote["line"], quote["team_scope"],
        h, a, quote["decimal_odds"])
        for h, ph in enumerate(hp)
        for a, pa in enumerate(ap)
    )


def _key(q):
    return (int(q["match_id"]), q["market_family"],
            None if q["line"] is None else quarter_line(q["line"]),
            q["team_scope"], q["selection"])


FREE_FEEDS = frozenset(("propline", "the_odds_api"))


def safe_decimal_quote(q):
    """Decode legacy PropLine American odds in memory; never mutate DB."""
    try:
        provider = str(q.get("provider", "")).strip().lower()
        if provider != "propline":
            price = decimal_price(q.get("decimal_odds"))
        else:
            provenance = q.get("source_provenance") or {}
            if provenance.get("odds_price_semantics") == "DECIMAL_PROPLINE_AMERICAN_V1":
                price = decimal_price(q.get("decimal_odds"))
            else:
                price = legacy_canonical_odds(
                    provider, q.get("decimal_odds"), q.get("source_snapshot_key"))
        return float(price) if price is not None else None
    except (ValueError, TypeError, KeyError, OverflowError):
        return None


def _free_group_key(q):
    return (int(q["match_id"]), q["provider"], str(q["bookmaker"]).casefold(),
            str(q["source_snapshot_key"]), q["market_family"],
            q["team_scope"], q["line"], aware(q["captured_at"]))


def verified_free_groups(quotes):
    """Only use self-consistent, complete same-book markets from free feeds."""
    grouped, conflicting, rejected = defaultdict(dict), set(), Counter()
    for q in quotes:
        provider = str(q.get("provider", "")).lower()
        if provider not in FREE_FEEDS:
            continue
        try:
            key = _free_group_key(q)
            side = q["selection"]
            if side not in SIDES.get(q["market_family"], ()):
                rejected["bad_free_market_selection"] += 1
                continue
            price = safe_decimal_quote(q)
            if price is None:
                rejected["unrecoverable_free_price"] += 1
                continue
            old = grouped[key].get(side)
            if old is not None and old != price:
                conflicting.add(key)
            grouped[key][side] = price
        except (KeyError, ValueError, TypeError, OverflowError):
            rejected["invalid_free_group"] += 1
    accepted = set()
    for key, sides in grouped.items():
        family = key[4]
        if key in conflicting or set(sides) != SIDES[family]:
            rejected["incomplete_or_conflicting_free_market"] += 1
            continue
        if family != "DOUBLE_CHANCE" and not complete_bookmaker_margin(sides.values()):
            rejected["implausible_free_market_margin"] += 1
            continue
        accepted.add(key)
    return accepted, dict(rejected)


def evaluate(quotes, forecasts, *, now):
    """First compare synchronized independent prices, then optional frozen EV.

    Never infers probability/EV solely from a higher price. If the source
    updated timestamp is unavailable in the canonical derivative, accept
    only a pinned immutable receipt with explicit lower provenance quality.
    """
    now = aware(now)
    if now is None:
        raise ValueError("now must be timezone-aware")
    clean, reasons = defaultdict(dict), Counter()
    good_free, free_rejections = verified_free_groups(quotes)
    reasons.update(free_rejections)
    seen_forecasts = set()
    valid_models = {}
    for row in forecasts:
        mid = int(row["match_id"])
        if mid in seen_forecasts:
            raise ValueError("duplicate frozen forecast for match")
        seen_forecasts.add(mid)
        decision, kickoff = aware(row.get("decision_asof")), aware(row.get("kickoff"))
        if (row.get("betting_allowed") is not False
                or row.get("status") != "FROZEN_RESEARCH_PREDICTION"
                or decision is None or kickoff is None
                or not decision < kickoff or not decision <= now < kickoff):
            reasons["invalid_or_expired_forecast"] += 1
            continue
        p = row.get("shot_proxy") or {}
        try:
            lh, la = float(p["lambda_home"]), float(p["lambda_away"])
            poisson(lh)
            poisson(la)
        except (ValueError, TypeError, KeyError, OverflowError):
            reasons["invalid_model_distribution"] += 1
            continue
        valid_models[mid] = (lh, la, kickoff)

    for q in quotes:
        if str(q.get("provider", "")).strip().lower() in {"oddspapi", "odds_papi"}:
            reasons["retired_provider"] += 1
            continue
        family = str(q.get("market_family", ""))
        if str(q.get("provider", "")).lower() in FREE_FEEDS:
            try:
                if _free_group_key(q) not in good_free:
                    reasons["free_market_not_coherent"] += 1
                    continue
            except (KeyError, ValueError, TypeError, OverflowError):
                reasons["invalid_free_group"] += 1
                continue
        if family not in SUPPORTED:
            reasons["unscored_market_family"] += 1
            continue
        try:
            key = _key(q)
            mid = key[0]
            odds = safe_decimal_quote(q)
            if odds is None:
                reasons["unrecoverable_decimal_price"] += 1
                continue
            captured = aware(q.get("captured_at"))
            source_at = aware(q.get("source_updated_at"))
            kickoff = aware(q.get("kickoff_at"))
            bookmaker = str(q["bookmaker"]).strip().casefold()
            if (q["selection"] not in SIDES[family]
                    or (family in ("TOTALS", "TEAM_TOTAL", "ASIAN_HANDICAP")) != (q["line"] is not None)
                    or (family != "TEAM_TOTAL" and q["team_scope"] != "NONE")
                    or (family == "TEAM_TOTAL" and q["team_scope"] not in ("HOME", "AWAY"))
                    or not bookmaker or not isfinite(odds) or not 1 < odds < 300):
                reasons["bad_market_contract"] += 1
                continue
            if (captured is None or kickoff is None or
                    not captured <= now < kickoff or
                    (now-captured).total_seconds() > QUOTE_MAX_AGE_SECONDS):
                reasons["stale_or_noncausal_quote"] += 1
                continue
            receipt_key = q.get("source_snapshot_key")
            if source_at is not None:
                if source_at > captured:
                    reasons["source_timestamp_after_capture"] += 1
                    continue
                freshness = "SOURCE_TIME_VERIFIED"
            elif receipt_key:
                # The canonical materializer currently writes NULL to
                # source_updated_at; the immutable snapshot key alone
                # confirms a receipt, not provider freshness.
                freshness = "RECEIPT_ONLY_SOURCE_TIME_UNKNOWN"
                reasons["source_time_not_stored"] += 1
            else:
                reasons["unverifiable_source_time_or_receipt"] += 1
                continue
            prior = clean[key].get(bookmaker)
            if (prior is None or prior["captured_at"] < captured
                    or (prior["captured_at"] == captured
                        and freshness == "SOURCE_TIME_VERIFIED"
                        and prior["source_freshness"] != "SOURCE_TIME_VERIFIED")):
                clean[key][bookmaker] = {
                    **q, "decimal_odds": odds, "captured_at": captured,
                    "source_updated_at": source_at, "kickoff_at": kickoff,
                    "source_freshness": freshness,
                }
        except (ValueError, KeyError, TypeError, OverflowError):
            reasons["invalid_quote"] += 1

    full_market_vectors = build_full_vectors(clean)
    all_rows = []
    for key, by_book in clean.items():
        mid = key[0]
        bids = sorted(by_book.values(), key=lambda q: (-q["decimal_odds"],
                                                       str(q["bookmaker"]).casefold()))
        for chosen in bids:
            others = [q for q in bids
                      if str(q["bookmaker"]).casefold() != str(chosen["bookmaker"]).casefold()
                      and abs((q["captured_at"]-chosen["captured_at"]).total_seconds())
                          <= BOOK_SYNC_SECONDS]
            if len(others) < MIN_OTHER_BOOKS:
                reasons["missing_synced_market_reference"] += 1
                continue
            ref = median(q["decimal_odds"] for q in others)
            premium = chosen["decimal_odds"]/ref-1
            price_candidate = premium >= MIN_PRICE_PREMIUM
            if not price_candidate:
                reasons["price_premium_below_threshold"] += 1
            model = valid_models.get(mid)
            edge = None
            if model and model[2] == chosen["kickoff_at"] and price_candidate:
                edge = expected_profit(
                    chosen["market_family"], chosen,
                    lambda_home=model[0], lambda_away=model[1])
            elif price_candidate:
                reasons["price_candidate_without_frozen_model"] += 1
            row = {
                "match_id": mid, "market": chosen["market_family"],
                "selection": chosen["selection"],
                "team_scope": chosen["team_scope"], "line": key[2],
                "bookmaker": chosen["bookmaker"], "provider": chosen["provider"],
                "odds": chosen["decimal_odds"], "market_reference_odds": ref,
                "reference_book_count": len(others), "price_premium": premium,
                "source_freshness": chosen["source_freshness"],
                "model_ev": edge, "model_available": edge is not None,
                "odds_ge_2": chosen["decimal_odds"] >= 2.0,
                "quote_captured_at": chosen["captured_at"].isoformat(),
                "decision_asof": now.isoformat(),
                "kickoff": chosen["kickoff_at"].isoformat(),
                "price_candidate": price_candidate,
                "research_candidate": price_candidate and edge is not None and edge >= MIN_MODEL_EV,
                "status": "UNVERIFIED_PRICE_DISCREPANCY",
            }
            # Separate *market-implied* price evidence from the optional
            # independent predictive model's EV. Neither is verified ROI.
            reference = (reference_for(row, full_market_vectors)
                         if price_candidate else
                         {"reference_status": "BELOW_PRICE_PREMIUM"})
            row.update(reference)
            row["market_value_candidate"] = bool(
                price_candidate and reference.get("market_reference_consistent") is True)
            if price_candidate:
                reasons[f"reference_{reference['reference_status'].lower()}"] += 1
            all_rows.append(row)
    all_rows.sort(key=lambda r: (
        not r["price_candidate"], not r["research_candidate"],
        -r["price_premium"], -(r["model_ev"] if r["model_ev"] is not None else -999),
        -r["odds"], r["match_id"], r["market"], r["selection"]))
    return all_rows, dict(reasons)



def unique_best_price_opportunities(rows):
    """One best available displayed price per distinct fixture/market/selection/line.

    This is NOT a betting selector: multiple retained selections can be
    correlated in the same fixture. Do not aggregate them as independent
    observations, return a bankroll recommendation, or claim tested EV.

    Only synchronized and vetted price_candidate offers are eligible;
    choose maximum displayed decimal odds, then newest capture on ties.
    Keep count of qualifying offers to make duplicate inflation visible.
    """
    by_key = {}
    for row in rows:
        if not row.get("price_candidate"):
            continue
        key = (
            row["match_id"], row["market"], row["selection"],
            row["team_scope"], row["line"],
        )
        prior = by_key.get(key)
        if prior is None:
            by_key[key] = (row, 1)
            continue
        current, count = prior
        challenger_rank = (
            float(row["odds"]), aware(row["quote_captured_at"]),
            str(row["bookmaker"]).casefold()
        )
        incumbent_rank = (
            float(current["odds"]), aware(current["quote_captured_at"]),
            str(current["bookmaker"]).casefold()
        )
        by_key[key] = (
            row if challenger_rank > incumbent_rank else current,
            count + 1,
        )
    best = [
        {**record, "qualifying_bookmaker_offers": count}
        for record, count in by_key.values()
    ]
    best.sort(key=lambda row: (
        -row["price_premium"],
        -row["odds"],
        row["match_id"], row["market"], row["selection"],
        str(row["line"]),
    ))
    return best
