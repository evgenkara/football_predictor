"""Pure, read-only scoring for frozen Telegram odds-policy comparisons.

Decision time is the earliest successful customer send for each prediction.
Selections use all eligible decisions (including not-yet-settled outcomes).
Settlement information is used ONLY for performance, never for pairing.
"""

from collections import defaultdict
from math import isfinite
from random import Random
from statistics import mean

SINGLE_CUTOFFS = (1.40, 1.50, 1.60, 1.70)
ODDS_BUCKETS = (
    ("1.40–<1.50", 1.40, 1.50),
    ("1.50–<1.60", 1.50, 1.60),
    ("1.60–<1.70", 1.60, 1.70),
    (">=1.70", 1.70, None),
)


def valid_price(price):
    try:
        price = float(price)
    except (TypeError, ValueError, OverflowError):
        return None
    return price if isfinite(price) and price > 1.0 else None


def is_resolved(row):
    return row["status"] == "SETTLED" and type(row["correct"]) is bool


def profit(row):
    return row["odds"] - 1.0 if row["correct"] else -1.0


def _quantile(sorted_values, fraction):
    if not sorted_values:
        return None
    position = (len(sorted_values) - 1) * fraction
    left = int(position)
    right = min(left + 1, len(sorted_values) - 1)
    return sorted_values[left] + (sorted_values[right] - sorted_values[left]) * (position - left)


def day_block_interval(resolved, *, draws=2000, seed=20261025):
    """95% descriptive interval for ROI, resampling full local match days."""
    by_day = defaultdict(list)
    for row in resolved:
        by_day[row["day"]].append(profit(row))
    days = sorted(by_day)
    if len(days) < 2:
        return None
    blocks = [(sum(by_day[day]), len(by_day[day])) for day in days]
    rng = Random(seed)
    values = []
    for _ in range(draws):
        choices = rng.choices(blocks, k=len(blocks))
        values.append(sum(p for p, _ in choices) / sum(n for _, n in choices))
    values.sort()
    return _quantile(values, .025), _quantile(values, .975)


def summarize(rows):
    resolved = [row for row in rows if is_resolved(row)]
    n = len(resolved)
    amount = sum(profit(row) for row in resolved)
    wins = sum(row["correct"] for row in resolved)
    return {
        "selected": len(rows),
        "resolved": n,
        "pending": sum(row["status"] == "PENDING" for row in rows),
        "void": sum(row["status"] == "VOID" for row in rows),
        "wins": wins,
        "win_rate": wins / n if n else None,
        "avg_odds": mean(row["odds"] for row in resolved) if n else None,
        "profit": amount,
        "roi": amount / n if n else None,
        "roi_day_ci95": day_block_interval(resolved) if n else None,
        "days": len({row["day"] for row in resolved}),
    }


def chronological_pairs(rows, *, low=1.40, high=1.50, min_combined=2.00):
    """Causal greedy pairing within each Kyiv match-day, two distinct games.

    Input rows must contain immutable odds and successful sent timestamps.
    No result, confidence, or same-day future score is inspected when pairing.
    """
    by_day = defaultdict(list)
    for row in rows:
        if low <= row["odds"] < high:
            by_day[row["day"]].append(row)

    result = []
    for day in sorted(by_day):
        waiting = None
        ordered = sorted(by_day[day], key=lambda r: (r["sent_at"], r["snapshot_id"]))
        for current in ordered:
            if current["sent_at"] >= current["kickoff"]:
                continue
            if waiting is None or current["sent_at"] >= waiting["kickoff"]:
                waiting = current
                continue
            if waiting["match_id"] == current["match_id"]:
                continue
            combined = waiting["odds"] * current["odds"]
            if combined < min_combined:
                continue
            statuses = (waiting["status"], current["status"])
            if "VOID" in statuses:
                status, correct = "VOID", None
            elif all(is_resolved(leg) for leg in (waiting, current)):
                status = "SETTLED"
                correct = waiting["correct"] and current["correct"]
            else:
                status, correct = "PENDING", None
            result.append({
                "day": day,
                "first_id": waiting["snapshot_id"],
                "second_id": current["snapshot_id"],
                "odds": combined,
                "status": status,
                "correct": correct,
                "decision_at": current["sent_at"],
            })
            waiting = None
    return result


def compare_policies(rows):
    """Fixed hypotheses. No optimization or retrospective best-arm selection."""
    result = {f"SINGLE_GE_{cutoff:.2f}": summarize(
        [r for r in rows if r["odds"] >= cutoff]
    ) for cutoff in SINGLE_CUTOFFS}
    for label, low, high in ODDS_BUCKETS:
        result[f"BAND_{label}"] = summarize([
            r for r in rows if low <= r["odds"] and (high is None or r["odds"] < high)
        ])
    result["PAIR_140_149_GE200"] = summarize(chronological_pairs(rows))
    return result


def report_line(label, stats):
    def pct(value):
        return "N/A" if value is None else f"{value * 100:+.2f}%"

    ci = stats["roi_day_ci95"]
    ci_text = "N/A" if ci is None else f"[{pct(ci[0])}, {pct(ci[1])}]"
    odds_text = "N/A" if stats["avg_odds"] is None else f"{stats['avg_odds']:.3f}"
    return (
        f"{label:<24} selected={stats['selected']:>4} settled={stats['resolved']:>4} "
        f"pending={stats['pending']:>3} void={stats['void']:>3} "
        f"wins={stats['wins']:>4} hit={pct(stats['win_rate']):>9} "
        f"odds={odds_text:>5} profit={stats['profit']:+8.2f}u "
        f"ROI={pct(stats['roi']):>9} dayCI95={ci_text} days={stats['days']}"
    )


def compare_hybrids(rows):
    """Fixed complete strategies: expensive singles, lower-priced causal 2-leg.

    Each single and each completed pair uses one unit of notional stake.
    Price at send is a reference, not a guaranteed executable parlay price.
    """
    results = {}
    for cutoff in (1.50, 1.60, 1.70):
        singles = [r for r in rows if r["odds"] >= cutoff]
        pairs = chronological_pairs(rows, high=cutoff)
        key = f"HYBRID_{int(cutoff * 100)}"
        results[key] = {
            "singles": summarize(singles),
            "pairs": summarize(pairs),
            "total": summarize(singles + pairs),
        }
    return results
