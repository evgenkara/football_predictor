"""Causal retrospective challenger of frozen Value Router observations.

No model is fitted. None of the frozen selected sides are changed. Odds are
historical matrix references, NOT verified executable parlay quotations.
Never uses outcome or settlement data to form selections/pairs.
"""

from collections import Counter, defaultdict
from datetime import datetime, timedelta
from math import isfinite
from random import Random
from zoneinfo import ZoneInfo

KYIV = ZoneInfo("Europe/Kyiv")
SINGLE_FLOORS = (1.50, 1.60, 1.70)
PAIR_MIN = 1.40
COMBINED_MIN = 2.00
MAX_PAIR_DECISION_AGE = timedelta(hours=6)
MARKET_SIDES = {
    "1X2": frozenset(("H", "D", "A")),
    "OU25": frozenset(("OVER", "UNDER")),
    "BTTS": frozenset(("YES", "NO")),
}


def instant(value):
    try:
        result = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return result if result.tzinfo is not None and result.utcoffset() is not None else None


def finite(value):
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if isfinite(number) else None


def prepare(candidates, settlements, *, expected_freeze=None):
    """Fail closed on duplicate or inconsistent identities; do not filter on outcomes."""
    by_match = {}
    skipped = Counter()
    for row in candidates:
        mid = int(row["match_id"])
        if expected_freeze is not None and row.get("freeze_sha256") != expected_freeze:
            raise ValueError(f"candidate freeze mismatch match_id={mid}")
        if mid in by_match:
            raise ValueError(f"duplicate frozen candidate match_id={mid}")
        by_match[mid] = row

    results = {}
    for result in settlements:
        mid = int(result["match_id"])
        if expected_freeze is not None and result.get("freeze_sha256") != expected_freeze:
            raise ValueError(f"settlement freeze mismatch match_id={mid}")
        if mid in results:
            raise ValueError(f"duplicate frozen settlement match_id={mid}")
        results[mid] = result

    valid = []
    for mid, row in by_match.items():
        if row.get("selected_market") not in MARKET_SIDES or row.get("selected_outcome") not in MARKET_SIDES[row["selected_market"]]:
            skipped["unsupported_market_or_side"] += 1
            continue
        price = finite(row.get("selected_odds"))
        if price is None or price <= 1.0:
            skipped["invalid_odds"] += 1
            continue
        count = row.get("bookmaker_count")
        if not isinstance(count, int) or isinstance(count, bool) or count < 2:
            skipped["insufficient_bookmakers"] += 1
            continue
        kickoff = instant(row.get("kickoff"))
        decision = instant(row.get("decision_asof"))
        if kickoff is None or decision is None or decision >= kickoff:
            skipped["noncausal_decision"] += 1
            continue
        settlement = results.get(mid)
        if settlement is not None:
            if any(settlement.get(key) != row.get(key) for key in ("selected_market", "selected_outcome")):
                raise ValueError(f"settlement selection identity changed for {mid}")
            price_at_settle = finite(settlement.get("selected_odds"))
            if price_at_settle is None or abs(price_at_settle - price) > 1e-8:
                raise ValueError(f"settlement price mismatch for {mid}")
        status = settlement.get("settlement_type") if settlement else "PENDING"
        if status not in ("FINISHED", "VOID", "PENDING"):
            raise ValueError(f"invalid settlement status match_id={mid}: {status}")
        hit = settlement.get("hit_selected") if settlement and status == "FINISHED" else None
        if status == "FINISHED" and type(hit) is not bool:
            raise ValueError(f"missing boolean result for match_id={mid}")
        valid.append({
            "match_id": mid,
            "market": row["selected_market"],
            "side": row["selected_outcome"],
            "odds": price,
            "kickoff": kickoff,
            "decision": decision,
            "day": kickoff.astimezone(KYIV).date().isoformat(),
            "status": status,
            "hit": hit,
        })
    return sorted(valid, key=lambda r: (r["decision"], r["match_id"])), dict(skipped)


def pair_settlement(first, second):
    """Reprice a bookmaker parlay after voided legs, without leaking results into selection.

    A void leg contributes odds 1.0; the other leg remains live.
    A void+pending pair is still pending. Both void means stake refunded.
    """
    legs = (first, second)
    active = [leg for leg in legs if leg["status"] != "VOID"]
    if not active:
        return "VOID", None, 1.0
    if any(leg["status"] != "FINISHED" for leg in active):
        return "PENDING", None, None
    effective = 1.0
    for leg in active:
        effective *= leg["odds"]
    return "FINISHED", all(leg["hit"] for leg in active), effective


def pair_below(rows, floor):
    """Greedy online matching by decision time; neither leg can have started.

    Waiting candidates are bounded by their kickoff and a six-hour decision
    difference. Settlement fields do not influence matching or candidate order.
    """
    if floor not in SINGLE_FLOORS:
        raise ValueError("not a frozen cutoff")
    waiting = defaultdict(list)
    pairs = []
    for row in sorted(rows, key=lambda r: (r["decision"], r["match_id"])):
        if not PAIR_MIN <= row["odds"] < floor:
            continue
        now = row["decision"]
        if now >= row["kickoff"]:
            continue
        day = row["day"]
        waiting[day] = [old for old in waiting[day]
                        if now < old["kickoff"] and now - old["decision"] <= MAX_PAIR_DECISION_AGE]
        partner_idx = next((i for i, old in enumerate(waiting[day])
                            if old["match_id"] != row["match_id"]
                            and old["odds"] * row["odds"] >= COMBINED_MIN), None)
        if partner_idx is None:
            waiting[day].append(row)
            continue
        first = waiting[day].pop(partner_idx)
        status, hit, effective_odds = pair_settlement(first, row)
        pairs.append({
            "type": "PAIR", "day": day,
            "match_ids": (first["match_id"], row["match_id"]),
            "markets": (first["market"], row["market"]),
            "odds": first["odds"] * row["odds"], "decision": now,
            "status": status, "hit": hit, "effective_odds": effective_odds,
        })
    return pairs


def as_single(row):
    return {"type": "SINGLE", "day": row["day"], "match_ids": (row["match_id"],),
            "markets": (row["market"],), "odds": row["odds"],
            "decision": row["decision"], "status": row["status"], "hit": row["hit"]}


def stats(bets):
    settled = [r for r in bets if r["status"] == "FINISHED"]
    profit = sum((r.get("effective_odds", r["odds"]) - 1.0)
                 if r["hit"] else -1.0 for r in settled)
    n = len(settled)
    return {"selected": len(bets), "settled": n,
            "void": sum(r["status"] == "VOID" for r in bets),
            "pending": sum(r["status"] == "PENDING" for r in bets),
            "wins": sum(r["hit"] is True for r in settled),
            "avg_odds": sum(r.get("effective_odds", r["odds"]) for r in settled) / n if n else None,
            "profit": profit, "roi": profit / n if n else None,
            "days": len({r["day"] for r in settled})}


def day_ci95(bets, *, seed=20261025, repetitions=1000):
    by_day = defaultdict(list)
    for row in bets:
        if row["status"] == "FINISHED":
            by_day[row["day"]].append((row.get("effective_odds", row["odds"]) - 1)
                                       if row["hit"] else -1)
    blocks = [(sum(v), len(v)) for _, v in sorted(by_day.items())]
    if len(blocks) < 2:
        return None
    random = Random(seed)
    samples = []
    for _ in range(repetitions):
        chosen = random.choices(blocks, k=len(blocks))
        samples.append(sum(p for p, _ in chosen) / sum(n for _, n in chosen))
    samples.sort()
    return samples[int((len(samples) - 1) * .025)], samples[int((len(samples) - 1) * .975)]


def replay(rows):
    policies = {}
    for floor in SINGLE_FLOORS:
        singles = [as_single(row) for row in rows if row["odds"] >= floor]
        pairs = pair_below(rows, floor)
        single_ids = {mid for bet in singles for mid in bet["match_ids"]}
        pair_ids = [mid for bet in pairs for mid in bet["match_ids"]]
        if len(set(pair_ids)) != len(pair_ids) or single_ids.intersection(pair_ids):
            raise ValueError("shared fixture across bets")
        policies[f"HYBRID_{int(round(100*floor))}"] = {
            "singles": singles, "pairs": pairs, "combined": singles + pairs,
        }
    return policies


def describe(title, bets):
    info = stats(bets)
    c = day_ci95(bets)
    pct = lambda v: "N/A" if v is None else f"{100*v:+.2f}%"
    ci = "N/A" if c is None else f"[{pct(c[0])},{pct(c[1])}]"
    avg = "N/A" if info["avg_odds"] is None else f"{info['avg_odds']:.3f}"
    return (f"{title:<18} N={info['selected']:>4} SETT={info['settled']:>4} "
            f"PEND={info['pending']:>3} VOID={info['void']:>3} "
            f"WIN={info['wins']:>4} AVG={avg:>5} "
            f"P/L={info['profit']:+8.2f}u ROI={pct(info['roi']):>9} "
            f"CI95_DAY={ci} DAYS={info['days']}")
