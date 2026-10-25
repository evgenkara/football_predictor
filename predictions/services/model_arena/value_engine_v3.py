"""Value Engine v3: causal market-relative selection with honest abstention.

Research only. Candidate Matrix v2 is the sole feature contract; targets are
separate. Every fitted weight and reliability bound uses older matches only.
Prices are archived median bookmaker odds, NOT executable betting tickets.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from math import isfinite, log, sqrt
from statistics import mean, pstdev
from zoneinfo import ZoneInfo

MARKETS = {"1X2": ("H", "D", "A"), "OU25": ("OVER", "UNDER"),
           "BTTS": ("YES", "NO")}
LABELS = {"1X2": "actual_1x2", "OU25": "actual_ou25",
          "BTTS": "actual_btts"}
ALLOWED_PROVIDERS = frozenset(("api_football", "beton_altenar",
                               "the_odds_api", "propline"))
EMBARGO = timedelta(hours=72)  # Results may arrive late: strict lag.
WEIGHTS = (0.0, 0.25, 0.5, 0.75, 1.0)
MIN_TRAIN = 160
MIN_TRAIN_DAYS = 21
MIN_VALIDATION = 48
MIN_VALIDATION_DAYS = 6
MIN_BIN = 25
MIN_EV = 0.035
MIN_PAIR_EV = 0.09
PAIR_WINDOW = timedelta(minutes=15)
KYIV = ZoneInfo("Europe/Kyiv")
FORBIDDEN = frozenset(("home_goals", "away_goals", "total_goals",
                       "actual_1x2", "actual_ou25", "actual_btts",
                       "target_hit", "settled", "hit_selected"))


def parse_time(value):
    try:
        dt = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return dt.astimezone(timezone.utc) if dt.tzinfo is not None and dt.utcoffset() is not None else None


def number(value):
    try:
        v = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return v if isfinite(v) else None


def probabilities(values, sides):
    if not isinstance(values, dict) or set(values) != set(sides):
        return None
    ps = [number(values.get(side)) for side in sides]
    if any(p is None or p <= 0 or p >= 1 for p in ps):
        return None
    total = sum(ps)
    if not 0.98 <= total <= 1.02:
        return None
    return {side: p / total for side, p in zip(sides, ps)}


def _check_no_targets(value):
    if isinstance(value, dict):
        if FORBIDDEN.intersection(value):
            raise ValueError("target fields detected inside feature payload")
        for v in value.values():
            _check_no_targets(v)
    elif isinstance(value, list):
        for v in value:
            _check_no_targets(v)


def extract(row):
    """Fail closed for noncausal features; individually unavailable markets skipped."""
    _check_no_targets(row)
    kickoff, decision = parse_time(row.get("kickoff")), parse_time(row.get("decision_asof"))
    if kickoff is None or decision is None or not decision < kickoff:
        return None
    match_id = int(row["match_id"])
    result = {"match_id": match_id, "kickoff": kickoff, "decision": decision,
              "day": kickoff.astimezone(KYIV).date().isoformat(), "markets": {}}
    if row.get("quality", {}).get("temporal_valid") is not True:
        return result
    for market, sides in MARKETS.items():
        model = row.get("models", {}).get(market, {})
        payload = row.get("markets", {}).get(market, {})
        if not isinstance(model, dict) or not isinstance(payload, dict):
            continue
        primary = probabilities(model.get("probability"), sides)
        if primary is None or not payload.get("available"):
            continue
        model_asof = parse_time(model.get("state_asof"))
        if (model_asof is None or model_asof > decision or model_asof >= kickoff
                or decision-model_asof > timedelta(hours=48)):
            continue
        quotes = {}
        provider_probs = []
        for provider, state in payload.get("providers", {}).items():
            if provider not in ALLOWED_PROVIDERS or not isinstance(state, dict):
                continue
            captured = parse_time(state.get("captured_at"))
            books = state.get("bookmaker_count")
            if not state.get("available") or state.get("fresh") is not True:
                continue
            if captured is None or captured > decision or captured >= kickoff:
                continue
            if not isinstance(books, int) or isinstance(books, bool) or books < 2:
                continue
            prices = state.get("median_odds")
            # Odds Foundation stores 1X2 as HOME/DRAW/AWAY, while
            # Candidate Matrix model probabilities and targets use H/D/A.
            # Never infer or silently reorder selection identities.
            if market == "1X2" and isinstance(prices, dict) and set(prices) == {"HOME", "DRAW", "AWAY"}:
                prices = {"H": prices["HOME"], "D": prices["DRAW"], "A": prices["AWAY"]}
            if not isinstance(prices, dict) or set(prices) != set(sides):
                continue
            odds = {side: number(prices[side]) for side in sides}
            if any(v is None or v <= 1.0 or v > 100 for v in odds.values()):
                continue
            inverse = {side: 1.0 / odds[side] for side in sides}
            norm = sum(inverse.values())
            if not 0.98 < norm < 1.50:
                continue
            fair = {side: inverse[side] / norm for side in sides}
            quotes[provider] = {"odds": odds, "fair": fair,
                                "captured": captured, "books": books}
            provider_probs.append(fair)
        if not quotes:
            continue
        fair = {side: mean(p[side] for p in provider_probs) for side in sides}
        aux_field = ("joint_probability" if market == "OU25"
                     else "m2b_probability" if market == "BTTS" else None)
        aux = probabilities(model.get(aux_field), sides) if aux_field else None
        primary_name = {"1X2": "V091", "OU25": "M16D", "BTTS": "M13U"}[market]
        alternatives = {primary_name: primary}
        if aux is not None:
            aux_name = {"OU25": "M16D_JOINT", "BTTS": "M2B_BTTS"}.get(market)
            alternatives[aux_name] = aux
        result["markets"][market] = {
            "fair": fair, "model": primary, "aux": aux,
            "variants": alternatives,
            "quotes": quotes,
            "odds": {side: min(q["odds"][side] for q in quotes.values())
                     for side in sides},
        }
    return result


def loss(probs, label):
    return -log(max(1e-9, min(1.0, probs[label])))


def blend(record, weight, variant=None):
    if variant is None:
        source = record["model"]
    else:
        source = record.get("variants", {}).get(variant)
        if source is None:
            return None
    return {side: (1-weight)*p + weight*source[side]
            for side, p in record["fair"].items()}


def fit_evidence(history, market):
    """Train on older matches; validate ONE preselected model/weight on later days.

    Every challenger competes only on the common own-side paired market data.
    Validation is NOT used to choose the winner or tune a threshold.
    """
    examples = [(row, label) for row, label in history
                if market in row["markets"] and label.get(market) in MARKETS[market]]
    examples.sort(key=lambda pair: (pair[0]["kickoff"], pair[0]["match_id"]))
    days = sorted({row["day"] for row, _ in examples})
    if len(examples) < MIN_TRAIN or len(days) < MIN_TRAIN_DAYS:
        return None
    cut_day = days[max(0, int(len(days)*.65)-1)]
    development = [(row, label) for row, label in examples if row["day"] <= cut_day]
    validation = [(row, label) for row, label in examples if row["day"] > cut_day]
    if len(validation) < MIN_VALIDATION or len({row["day"] for row, _ in validation}) < MIN_VALIDATION_DAYS:
        return None

    variants = sorted(set().union(*(row["markets"][market].get("variants", {})
                                    for row, _ in development)))
    contenders = []
    for variant in variants:
        eligible = [(r, label) for r, label in development
                    if variant in r["markets"][market].get("variants", {})]
        if len(eligible) < 100 or len(eligible) < int(len(development)*.8):
            continue
        for weight in WEIGHTS:
            if weight <= 0:
                continue
            differences = [
                loss(r["markets"][market]["fair"], labels[market]) -
                loss(blend(r["markets"][market], weight, variant), labels[market])
                for r, labels in eligible
            ]
            contenders.append((mean(differences), variant, weight))
    if not contenders:
        return None
    _, winner, weight = max(contenders, key=lambda x: (x[0], x[1], -x[2]))

    held_out = [(r, label) for r, label in validation
                if winner in r["markets"][market].get("variants", {})]
    if (len(held_out) < MIN_VALIDATION or
            len({r["day"] for r, _ in held_out}) < MIN_VALIDATION_DAYS):
        return None

    deltas = defaultdict(list)
    for row, labels in held_out:
        state = row["markets"][market]
        target = labels[market]
        diff = loss(state["fair"], target)-loss(blend(state, weight, winner), target)
        deltas[row["day"]].append(diff)
    means = [mean(v) for _, v in sorted(deltas.items())]
    improvement = mean(means)
    se = pstdev(means)/sqrt(len(means)) if len(means) > 1 else 1.0
    lower_improvement = improvement-2.33*se
    if lower_improvement <= 0.003:
        return None
    return {"weight": weight, "variant": winner, "valid": held_out,
            "improvement_lcb": lower_improvement,
            "n": len(examples), "days": len(days)}

def lower_probability(market, side, estimate, evidence):
    """Empirical rolling reliability adjustment, side and probability-local."""
    similar = defaultdict(list)
    for previous, labels in evidence["valid"]:
        state = previous["markets"][market]
        prediction = blend(state, evidence["weight"], evidence["variant"])[side]
        if abs(prediction-estimate) <= 0.10:
            similar[previous["day"]].append(
                (1.0 if labels[market] == side else 0.0)-prediction)
    if sum(len(v) for v in similar.values()) < MIN_BIN or len(similar) < 6:
        return None
    # Day-block SE: 10 correlated fixtures on one matchday aren't 10
    # independent calibration days.
    daily = [mean(v) for _, v in sorted(similar.items())]
    bias = mean(daily)
    se = pstdev(daily)/sqrt(len(daily))
    return max(0.0, estimate + min(0.0, bias-1.645*se) - 0.01)


def choose(row, fitted):
    """One best edge across available markets; NO_PICK is first class."""
    winners = []
    for market, state in row["markets"].items():
        evidence = fitted.get(market)
        if not evidence:
            continue
        w = evidence["weight"]
        variant = evidence["variant"]
        selected = state.get("variants", {}).get(variant)
        forecast = blend(state, w, variant)
        if selected is None or forecast is None:
            continue
        for side in MARKETS[market]:
            raw_delta = selected[side]-state["fair"][side]
            if raw_delta <= 0:
                continue
            # Correlated alternatives must not vote as independent evidence.
            # The validated variant wins by past proper score, not majority.
            p_lower = lower_probability(market, side, forecast[side], evidence)
            odds = state["odds"][side]
            if p_lower is None or not 1.30 <= odds <= 5.0:
                continue
            edge = odds*p_lower-1.0
            if edge < MIN_EV:
                continue
            winners.append({
                "match_id": row["match_id"], "market": market, "side": side,
                "odds": odds, "probability": forecast[side], "p_lower": p_lower,
                "edge_lcb": edge, "market_p": state["fair"][side],
                "model_p": selected[side], "model_id": variant,
                "weight": w, "quotes": state["quotes"],
                "day": row["day"], "kickoff": row["kickoff"],
                "decision": row["decision"],
            })
    if not winners:
        return {"match_id": row["match_id"], "status": "NO_PICK",
                "reason": "NO_VERIFIED_CONSERVATIVE_VALUE", "decision": row["decision"],
                "kickoff": row["kickoff"], "day": row["day"]}
    pick = max(winners, key=lambda p: (p["edge_lcb"], -p["odds"],
                                       p["market"], p["side"]))
    return {**pick, "status": "SINGLE", "reason": "POSITIVE_CALIBRATED_EDGE"}


def build_pairs(singles, *, built_at=None):
    """Online deterministic two-leg formation, with no future candidate lookahead.

    A prospective collect uses built_at=actual now and frozen decisions.
    Replay processes candidates in decision order, never examining later legs
    until their decision actually exists.
    """
    waiting = defaultdict(list)
    used = set()
    pairs = []
    singles = [s for s in singles if s["status"] == "SINGLE"]
    for current in sorted(singles, key=lambda p: (p["decision"], p["match_id"])):
        now = current["decision"]
        if built_at is not None:
            if now > built_at or current["kickoff"] <= built_at:
                continue
            observed = built_at
        else:
            observed = now
        day = current["day"]
        waiting[day] = [p for p in waiting[day]
                        if p["match_id"] not in used and
                        p["kickoff"] > observed and
                        now-p["decision"] <= PAIR_WINDOW]
        proposals = []
        for older in waiting[day]:
            if older["match_id"] == current["match_id"]:
                continue
            for provider in sorted(set(older["quotes"]) & set(current["quotes"])):
                a, b = older["quotes"][provider], current["quotes"][provider]
                if (a["captured"] > observed or b["captured"] > observed
                        or observed-a["captured"] > PAIR_WINDOW
                        or observed-b["captured"] > PAIR_WINDOW):
                    continue
                price = a["odds"][older["side"]]*b["odds"][current["side"]]
                edge = price*older["p_lower"]*current["p_lower"]-1.0
                if price < 2.0 or edge < MIN_PAIR_EV:
                    continue
                proposals.append((edge, older, provider, price))
        if proposals:
            edge, older, provider, price = sorted(
                proposals, key=lambda x: (-x[0], x[1]["match_id"], x[2]))[0]
            used.update((older["match_id"], current["match_id"]))
            waiting[day] = [x for x in waiting[day] if x["match_id"] not in used]
            pairs.append({"type": "PAIR",
                          "match_ids": (older["match_id"], current["match_id"]),
                          "legs": (older, current), "provider": provider,
                          "odds": price, "edge_lcb": edge, "day": day,
                          "decision": now})
        else:
            waiting[day].append(current)
    return pairs

def chronological(features, targets):
    """Prequential research replay. Labels enter the training set after embargo."""
    prepared = [extract(r) for r in features]
    rows = [r for r in prepared if r is not None]
    ids = [r["match_id"] for r in rows]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate feature match identity")
    rows.sort(key=lambda r: (r["decision"], r["match_id"]))
    result_by_id = {}
    for t in targets:
        mid = int(t["match_id"])
        if mid in result_by_id:
            raise ValueError("duplicate target match identity")
        if all(t.get(LABELS[m]) in MARKETS[m] for m in MARKETS):
            result_by_id[mid] = {m: t[LABELS[m]] for m in MARKETS}
    labels = [(r, result_by_id[r["match_id"]]) for r in rows
              if r["match_id"] in result_by_id]
    decisions = []
    # One frozen calibration per UTC decision-day: saves repeated fitting and
    # never uses a result that arrived later during that day.
    calibration_day = None
    fitted = {}
    for row in rows:
        day = row["decision"].date()
        if day != calibration_day:
            past = [(old, label) for old, label in labels
                    if old["kickoff"]+EMBARGO <= row["decision"]]
            fitted = {m: fit_evidence(past, m) for m in MARKETS}
            calibration_day = day
        decisions.append(choose(row, fitted))
    return decisions, result_by_id


def summarize(decisions, labels):
    by_market = defaultdict(list)
    for pick in decisions:
        if pick["status"] != "SINGLE" or pick["match_id"] not in labels:
            continue
        win = labels[pick["match_id"]][pick["market"]] == pick["side"]
        by_market[pick["market"]].append((pick["odds"]-1.0) if win else -1.0)
    pairs = build_pairs(decisions)
    pair_profits = []
    for bet in pairs:
        if all(leg["match_id"] in labels for leg in bet["legs"]):
            hit = all(labels[leg["match_id"]][leg["market"]] == leg["side"]
                      for leg in bet["legs"])
            pair_profits.append(bet["odds"]-1.0 if hit else -1.0)
    def metrics(values):
        return {"n": len(values), "profit": round(sum(values), 4),
                "roi": round(mean(values), 6) if values else None}
    return {"total_matches": len(decisions),
            "no_pick": sum(d["status"] == "NO_PICK" for d in decisions),
            "singles": metrics([v for values in by_market.values() for v in values]),
            "by_market": {m: metrics(by_market[m]) for m in MARKETS},
            "pairs": metrics(pair_profits),
            "pairs_total": len(pairs)}
