"""Causal 1X2 expert scout on prospective Candidate Outcome v2 tickets.

Uses original T24 snapshot prices and side probabilities, never reconstructed odds.
M10R/M7R excluded: historical shadow lacks trustworthy scoring_asof timestamp.
This is prequential paper evidence, NOT a production/executable bet selector.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from math import isfinite, log, sqrt
from statistics import mean, pstdev
from zoneinfo import ZoneInfo


def parse_time(value):
    try:
        result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return result.astimezone(timezone.utc) if result.tzinfo else None
    except (TypeError, ValueError, OverflowError):
        return None


def number(value):
    try:
        result = float(value)
        return result if isfinite(result) else None
    except (TypeError, ValueError, OverflowError):
        return None

EXPERTS = {
    "M2B": "m2b_probability",
    "M3B": "m3b_probability",
    "M4": "m4_probability",
    "M5": "m5_probability",
    "M6": "m6_probability",
    "FP3_AVG": "fp3_avg_probability",
    "RICH_AVG": "rich_avg_probability",
    "ALL5_AVG": "all5_avg_probability",
}
OUTCOME_KEYS = {0: "H", 1: "D", 2: "A"}
SHRINK = (0.25, 0.50, 0.75, 1.0)
EMBARGO = timedelta(hours=72)
MIN_TRAIN = 150
MIN_TRAIN_DAYS = 20
MIN_VALID = 55
MIN_VALID_DAYS = 7
MIN_RELIABILITY = 25
MIN_RELIABILITY_DAYS = 6
MIN_EV = .035
TZ = ZoneInfo("Europe/Kyiv")


def logloss(prob, hit):
    p = min(1.0-1e-9, max(1e-9, prob))
    return -log(p if hit else 1.0-p)


def _valid_probability(value):
    v = number(value)
    return v if v is not None and 0 < v < 1 else None


def prepare(candidates, settlements, *, freeze_hash):
    """Return future-knowable candidate facts and separately verified outcomes."""
    by_match = defaultdict(list)
    seen = set()
    counters = Counter()
    for raw in candidates:
        match_id = int(raw["match_id"])
        outcome = int(raw["outcome"])
        key = (match_id, outcome)
        if key in seen:
            raise ValueError(f"duplicate candidate key {key}")
        seen.add(key)
        if raw.get("freeze_sha256") != freeze_hash:
            raise ValueError(f"candidate freeze mismatch {key}")
        if outcome not in OUTCOME_KEYS or raw.get("outcome_key") != OUTCOME_KEYS[outcome]:
            raise ValueError(f"invalid outcome identity {key}")
        decision = parse_time(raw.get("frozen_at"))
        captured = parse_time(raw.get("snapshot_captured_at"))
        source_at = parse_time(raw.get("snapshot_source_updated_at"))
        kickoff = parse_time(raw.get("kickoff"))
        if (not all((decision, captured, source_at, kickoff))
                or not captured <= decision < kickoff
                or not source_at <= decision):
            counters["noncausal"] += 1
            continue
        odds, market = number(raw.get("odds")), _valid_probability(raw.get("market_probability"))
        if odds is None or not 1.40 <= odds < 3.00 or market is None:
            counters["bad_price_or_market"] += 1
            continue
        if "snapshot_id" not in raw:
            counters["missing_snapshot"] += 1
            continue
        probabilities = {}
        for name, field in EXPERTS.items():
            p = _valid_probability(raw.get(field))
            if p is not None:
                probabilities[name] = p
        if not probabilities:
            counters["no_experts"] += 1
            continue
        by_match[match_id].append({
            "match_id": match_id, "outcome": outcome, "side": OUTCOME_KEYS[outcome],
            "odds": odds, "market": market, "models": probabilities,
            "decision": decision, "captured": captured, "kickoff": kickoff,
            "snapshot_id": int(raw["snapshot_id"]),
            "day": kickoff.astimezone(TZ).date().isoformat(),
        })
    tickets = []
    for match_id, rows in by_match.items():
        if len({(r["decision"], r["captured"], r["kickoff"], r["snapshot_id"])
                for r in rows}) != 1:
            # Never select across different times/snapshots of one fixture.
            counters["inconsistent_fixture_snapshot"] += len(rows)
            continue
        tickets.extend(rows)

    results = {}
    for raw in settlements:
        key = (int(raw["match_id"]), int(raw["outcome"]))
        if key in results:
            raise ValueError(f"duplicate settlement {key}")
        if raw.get("freeze_sha256") != freeze_hash:
            raise ValueError(f"settlement freeze mismatch {key}")
        if type(raw.get("hit")) is not bool or raw.get("outcome_key") != OUTCOME_KEYS.get(key[1]):
            raise ValueError(f"invalid settlement {key}")
        observed = parse_time(raw.get("settled_at"))
        if observed is None:
            raise ValueError(f"missing settlement timestamp {key}")
        actual = int(raw["actual_outcome"])
        if actual not in OUTCOME_KEYS or raw["hit"] != (actual == key[1]):
            raise ValueError(f"contradictory result/hit identity {key}")
        results[key] = {"hit": raw["hit"], "observed": observed,
                        "actual": actual}
    match_results = defaultdict(set)
    for (match_id, _), res in results.items():
        match_results[match_id].add(res["actual"])
    if any(len(x) != 1 for x in match_results.values()):
        raise ValueError("contradictory settled match outcome")
    # Target data are *not* joined to prediction records; only accessed after
    # decision time while constructing past training and post-hoc performance.
    return sorted(tickets, key=lambda r: (r["decision"], r["match_id"], r["outcome"])), results, dict(counters)


def blend(row, model, weight):
    return row["market"]*(1-weight) + row["models"][model]*weight


def fit(history):
    """Development-only model choice; subsequent validation is locked."""
    if len(history) < MIN_TRAIN:
        return None
    days = sorted({row["day"] for row, _ in history})
    if len(days) < MIN_TRAIN_DAYS:
        return None
    cut = days[int(len(days)*.65)-1]
    dev = [(r, label) for r, label in history if r["day"] <= cut]
    valid = [(r, label) for r, label in history if r["day"] > cut]
    if len(valid) < MIN_VALID or len({r["day"] for r, _ in valid}) < MIN_VALID_DAYS:
        return None
    contenders = []
    for expert in EXPERTS:
        subset = [(r, y) for r, y in dev if expert in r["models"]]
        if len(subset) < .8*len(dev):
            continue
        for weight in SHRINK:
            delta = mean(logloss(r["market"], y)-logloss(blend(r, expert, weight), y)
                         for r, y in subset)
            contenders.append((delta, expert, weight))
    if not contenders:
        return None
    _, expert, weight = max(contenders, key=lambda a: (a[0], a[1], -a[2]))
    holdout = [(r, y) for r, y in valid if expert in r["models"]]
    if len(holdout) < MIN_VALID or len({r["day"] for r, _ in holdout}) < MIN_VALID_DAYS:
        return None
    deltas = defaultdict(list)
    for row, y in holdout:
        deltas[row["day"]].append(logloss(row["market"], y) -
                                  logloss(blend(row, expert, weight), y))
    block = [mean(vals) for _, vals in sorted(deltas.items())]
    lcb = mean(block)-2.33*pstdev(block)/sqrt(len(block))
    if lcb <= .003:
        return None
    return {"expert": expert, "weight": weight, "valid": holdout,
            "lcb": lcb, "n": len(history), "days": len(days)}


def probability_lower_bound(row, evidence):
    expert, weight = evidence["expert"], evidence["weight"]
    p = blend(row, expert, weight)
    days = defaultdict(list)
    for historical, hit in evidence["valid"]:
        if historical["outcome"] != row["outcome"] or expert not in historical["models"]:
            continue
        forecast = blend(historical, expert, weight)
        if abs(forecast-p) <= .12:
            days[historical["day"]].append(float(hit)-forecast)
    if (sum(len(xs) for xs in days.values()) < MIN_RELIABILITY
            or len(days) < MIN_RELIABILITY_DAYS):
        return None
    residuals = [mean(xs) for _, xs in sorted(days.items())]
    conservative_residual = mean(residuals)-1.645*pstdev(residuals)/sqrt(len(residuals))
    return max(0.0, p + min(0.0, conservative_residual) - .01)


def choose_match(rows, evidence):
    if evidence is None:
        return None
    possible = []
    for row in rows:
        expert = evidence["expert"]
        if expert not in row["models"] or row["models"][expert] <= row["market"]:
            continue
        lower = probability_lower_bound(row, evidence)
        if lower is None:
            continue
        edge = row["odds"]*lower-1
        if edge >= MIN_EV:
            possible.append((edge, row, lower))
    if not possible:
        return None
    edge, row, lower = max(possible, key=lambda t: (t[0], -t[1]["match_id"],
                                                   -t[1]["outcome"]))
    return {"match_id": row["match_id"], "side": row["side"],
            "outcome": row["outcome"], "day": row["day"], "decision": row["decision"],
            "kickoff": row["kickoff"], "odds": row["odds"],
            "expert": evidence["expert"], "weight": evidence["weight"],
            "probability_lower": lower, "edge_lower": edge}


def replay(tickets, results, *, counters=None):
    """Frozen daily prequential selection. No settlement may precede its creation."""
    by_match = defaultdict(list)
    for row in tickets:
        by_match[row["match_id"]].append(row)
    batches = sorted(by_match.values(), key=lambda group: (
        group[0]["decision"], group[0]["match_id"]))
    evaluated = []
    current_day, evidence = None, None
    choices = []
    for group in batches:
        now = group[0]["decision"]
        day = now.date()
        if day != current_day:
            past = []
            for row in tickets:
                settlement = results.get((row["match_id"], row["outcome"]))
                if (settlement is not None
                        and row["kickoff"] + EMBARGO <= now
                        and settlement["observed"] <= now):
                    past.append((row, settlement["hit"]))
            evidence = fit(past)
            current_day = day
        pick = choose_match(group, evidence)
        if counters is not None:
            counters["evidence_ready" if evidence else "insufficient_evidence"] += 1
            counters["selected" if pick else "no_pick"] += 1
        choices.append(pick)
        if pick:
            settlement = results.get((pick["match_id"], pick["outcome"]))
            if settlement is not None:
                evaluated.append((pick, settlement))
    return choices, evaluated


def summarize(tickets, choices, evaluated):
    experts = defaultdict(list)
    for row in tickets:
        for expert, p in row["models"].items():
            if expert in EXPERTS:
                experts[expert].append((row, p))
    coverage = {}
    for expert, rows in sorted(experts.items()):
        coverage[expert] = len(rows)
    profits = [(p["odds"]-1 if r["hit"] else -1) for p, r in evaluated]
    return {"tickets": len(tickets), "matches": len({r["match_id"] for r in tickets}),
            "decisions": len(choices), "no_pick": sum(x is None for x in choices),
            "selected": sum(x is not None for x in choices),
            "settled": len(evaluated), "profit": sum(profits),
            "roi": mean(profits) if profits else None,
            "coverage": coverage}
