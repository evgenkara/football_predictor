"""Two predeclared goal-shape challengers against frozen SOS v3 (no fitting).

All three distributions have exactly the SAME saved final 1X2 marginals.
Only goal-market and exact-score shapes are compared on one paired cohort.
Chosen after Oct 20 scores were seen; thus the test starts Oct 21 UTC.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
import math
from statistics import mean

from predictions.services.pro_analytics_goals import _coherent_joint_matrix
from predictions.services.pro_goal_temporal_validation import (
    GRID, MARKETS, MIN_LEAGUE_N, MIN_LEAGUES, MIN_TEST,
    _day, _markets, _outcomes, _paired_interval, _prediction,
)
from predictions.services.pro_sos_v3_frozen import WEIGHT, lock_digest, validate_lock

START = datetime(2026, 10, 21, tzinfo=timezone.utc)
END_EXCLUSIVE = datetime(2026, 11, 18, tzinfo=timezone.utc)
MIN_ACTIVE_DAYS = 14
CHALLENGERS = ("AD_GOALS", "SOS_AD_50_50")
BENCHMARK = "SOS_V3_FROZEN_075"
EPS = 1e-15


def _mixed(first, second, weight_first):
    return [
        [weight_first * first[h][a] + (1 - weight_first) * second[h][a]
         for a in range(GRID)]
        for h in range(GRID)
    ]


def _score_prob(grid, h, a):
    return max(grid[h][a], EPS)


def evaluate_goal_challengers(rows, lock, *, cutoff=END_EXCLUSIVE):
    """Locked 28-day forward protocol: evaluate matched outcomes, never fit.

    The report cannot select a champion; labels are descriptive until a
    separate precommitted final review. Zero writes, no provider HTTP.
    """
    validate_lock(lock)
    if cutoff.tzinfo is None:
        raise ValueError("Cutoff must be timezone-aware")
    cutoff = min(cutoff.astimezone(timezone.utc), END_EXCLUSIVE)
    metrics = ("exact_score", *MARKETS)
    observed = {model: {market: [] for market in metrics}
                for model in CHALLENGERS}
    league_rows = {model: defaultdict(lambda: defaultdict(list))
                   for model in CHALLENGERS}
    seen = set()
    valid = 0
    rejected = 0
    dates = set()
    for row in sorted(rows, key=lambda r: (r["kickoff"], r["id"])):
        ts = row["kickoff"]
        if (ts.tzinfo is None or ts.utcoffset() is None
                or not START <= ts.astimezone(timezone.utc) < cutoff):
            continue
        mid = row["match_id"]
        if mid in seen:
            continue
        seen.add(mid)
        try:
            if any(row[key].tzinfo is None or row[key].utcoffset() is None
                   for key in ("generated_at", "data_cutoff", "artifact_fit_cutoff")):
                raise ValueError("Naive saved forecast cutoff")
            if not (row["data_cutoff"] <= row["generated_at"] < ts
                    and row["artifact_fit_cutoff"] <= row["generated_at"]
                    and row["artifact_fit_cutoff"] <= START):
                raise ValueError("Future or refitted forecast")
            h, a = row["home_score"], row["away_score"]
            if (type(h) is not int or type(a) is not int
                    or not 0 <= h < GRID or not 0 <= a < GRID):
                raise ValueError("Invalid actual score")
            prior, sos, _, _ = _prediction(
                row, lock["mean_home_goals"], lock["mean_away_goals"]
            )
            target = (row["p_home"], row["p_draw"], row["p_away"])
            ad, _ = _coherent_joint_matrix(
                lambda_home=row["ad_lambda_home"],
                lambda_away=row["ad_lambda_away"],
                target_1x2=target,
            )
            baseline = _mixed(sos, prior, WEIGHT)
            candidates = {
                "AD_GOALS": ad,
                "SOS_AD_50_50": _mixed(sos, ad, .5),
            }
            truth = _outcomes(row)
            base_probs = _markets(baseline)
            base_score_loss = -math.log(_score_prob(baseline, h, a))
            scored = {}
            for model, grid in candidates.items():
                probs = _markets(grid)
                scored[model] = {
                    "exact_score":
                        -math.log(_score_prob(grid, h, a)) - base_score_loss,
                    **{
                        market:
                            (probs[market] - truth[market]) ** 2
                            - (base_probs[market] - truth[market]) ** 2
                        for market in MARKETS
                    },
                }
        except (KeyError, TypeError, ValueError, OverflowError,
                IndexError, ZeroDivisionError):
            rejected += 1
            continue
        day = _day(ts)
        dates.add(day)
        valid += 1
        league = str(row["match__tournament_id"])
        for model, scores in scored.items():
            for market, delta in scores.items():
                observed[model][market].append((day, delta))
                league_rows[model][market][league].append(delta)

    duration_done = cutoff >= END_EXCLUSIVE
    sufficient = valid >= MIN_TEST and len(dates) >= MIN_ACTIVE_DAYS
    result = {
        "status": ("READY_FOR_INDEPENDENT_REVIEW" if duration_done and sufficient
                   else "INSUFFICIENT_COVERAGE" if duration_done
                   else "COLLECTING_FORWARD_MATCHES"),
        "auto_publish": False,
        "auto_select": False,
        "frozen_sos_weight": WEIGHT,
        "frozen_lock_sha256": lock_digest(lock),
        "control": BENCHMARK,
        "candidates": list(CHALLENGERS),
        "comparison": "same_1x2_marginals_paired_goal_distribution",
        "new_matches": valid,
        "active_days": len(dates),
        "rejected_matches": rejected,
        "forward_start_utc": START.isoformat(),
        "forward_end_exclusive_utc": END_EXCLUSIVE.isoformat(),
        "evaluated_through_exclusive_utc": cutoff.isoformat(),
        "minimum_matches": MIN_TEST,
        "minimum_active_days": MIN_ACTIVE_DAYS,
        "markets": {},
    }
    for model in CHALLENGERS:
        model_metrics = {}
        for name in metrics:
            paired = _paired_interval(observed[model][name])
            league_eligible = [
                (league, mean(values), len(values))
                for league, values in league_rows[model][name].items()
                if len(values) >= MIN_LEAGUE_N
            ]
            league_eligible.sort(key=lambda v: (-v[2], v[0]))
            worse = sum(delta > 0 for _, delta, _ in league_eligible)
            ci = paired["day_bootstrap_ci95"]
            robust = len(league_eligible) >= MIN_LEAGUES and 3 * worse <= len(league_eligible)
            model_metrics[name] = {
                **paired,
                "metric": ("paired_exact_score_nll_delta_vs_sos_v3"
                           if name == "exact_score"
                           else "paired_brier_delta_vs_sos_v3"),
                "leagues_with_50plus": len(league_eligible),
                "leagues_worse_than_sos_v3": worse,
                # Positive evidence is NOT an automatic winning model.
                "evidence": ("POSITIVE_SHADOW_EVIDENCE" if duration_done and sufficient
                             and robust and ci and ci[1] < 0
                             else "INSUFFICIENT_EVIDENCE"),
                "top_leagues": [
                    {"tournament_id": league, "n": count, "delta": round(delta, 6)}
                    for league, delta, count in league_eligible[:12]
                ],
            }
        result["markets"][model] = model_metrics
    return result
