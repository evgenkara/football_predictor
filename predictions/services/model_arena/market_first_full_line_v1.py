"""Market-first full-time goals line scanner. Pure, no publication or model fitting.

Uses exactly one pre-kickoff frozen goal-intensity forecast per fixture,
actual separately stored bookmaker offers, and other books' same-selection
prices as a market reference. Predicted EV is provisional, NOT verified edge.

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


def evaluate(quotes, forecasts, *, now):
    """Price discovery first, then model EV; never output executable picks.

    Quote selection uses latest eligible quote per bookmaker, with
    cross-book timestamp synchronization for a valid price comparison.
    The model was frozen earlier than kickoff; no target result is read.
    """
    now = aware(now)
    if now is None:
        raise ValueError("now must be timezone-aware")
    clean, reasons = defaultdict(dict), Counter()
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
            lh = float(p["lambda_home"])
            la = float(p["lambda_away"])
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
        family = str(q["market_family"])
        if family not in SUPPORTED:
            reasons["unscored_market_family"] += 1
            continue
        try:
            key = _key(q)
            odds = float(q["decimal_odds"])
            captured, source_at = aware(q["captured_at"]), aware(q.get("source_updated_at"))
            mid = key[0]
            bookmaker = str(q["bookmaker"]).strip().casefold()
            if (q["selection"] not in SIDES[family]
                    or (family in ("TOTALS", "TEAM_TOTAL", "ASIAN_HANDICAP")) != (q["line"] is not None)
                    or (family != "TEAM_TOTAL" and q["team_scope"] != "NONE")
                    or (family == "TEAM_TOTAL" and q["team_scope"] not in ("HOME", "AWAY"))
                    or not bookmaker or not isfinite(odds) or not 1 < odds < 300):
                reasons["bad_market_contract"] += 1
                continue
            model = valid_models.get(mid)
            if model is None:
                reasons["missing_frozen_forecast"] += 1
                continue
            if (captured is None or source_at is None or
                    not source_at <= captured <= now < model[2] or
                    (now-captured).total_seconds() > QUOTE_MAX_AGE_SECONDS):
                reasons["stale_or_noncausal_quote"] += 1
                continue
            token = (bookmaker, key)
            prior = clean[key].get(bookmaker)
            if prior is None or prior["captured_at"] < captured:
                clean[key][bookmaker] = {
                    **q, "decimal_odds": odds,
                    "captured_at": captured,
                    "source_updated_at": source_at,
                }
        except (ValueError, KeyError, TypeError, OverflowError):
            reasons["invalid_quote"] += 1
            continue

    all_rows = []
    for key, by_book in clean.items():
        mid = key[0]
        model = valid_models[mid]
        bids = sorted(by_book.values(), key=lambda q: (-q["decimal_odds"], q["bookmaker"]))
        for chosen in bids:
            others = [q for q in bids
                      if str(q["bookmaker"]).casefold() != str(chosen["bookmaker"]).casefold()
                      and abs((q["captured_at"]-chosen["captured_at"]).total_seconds()) <= BOOK_SYNC_SECONDS]
            if len(others) < MIN_OTHER_BOOKS:
                reasons["missing_synced_market_reference"] += 1
                continue
            reference = median(q["decimal_odds"] for q in others)
            premium = chosen["decimal_odds"]/reference-1
            edge = expected_profit(
                chosen["market_family"], chosen,
                lambda_home=model[0], lambda_away=model[1])
            row = {
                "match_id": mid, "market": chosen["market_family"],
                "selection": chosen["selection"],
                "team_scope": chosen["team_scope"], "line": key[2],
                "bookmaker": chosen["bookmaker"],
                "provider": chosen["provider"],
                "odds": chosen["decimal_odds"], "market_reference_odds": reference,
                "price_premium": premium, "model_ev": edge,
                "odds_ge_2": chosen["decimal_odds"] >= 2.0,
                "quote_captured_at": chosen["captured_at"].isoformat(),
                "decision_asof": now.isoformat(),
                "kickoff": model[2].isoformat(),
                "research_candidate": premium >= MIN_PRICE_PREMIUM and edge >= MIN_MODEL_EV,
                "status": "UNVERIFIED_PRICE_DISCREPANCY",
            }
            all_rows.append(row)
    all_rows.sort(key=lambda r: (
        not r["research_candidate"], -r["price_premium"], -r["model_ev"],
        -r["odds"], r["match_id"], r["market"], r["selection"]))
    return all_rows, dict(reasons)
