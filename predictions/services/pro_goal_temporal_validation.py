"""Causally chronological calibration/evidence for PRO goal markets.

Entirely offline, pure functions, no database/provider calls. No publication.
A *single* blend of 1X2-conditioned score matrices is tuned on calibration
matches; 1X2 and all goal markets therefore remain mutually coherent.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
import math
import random
from statistics import mean

from predictions.services.pro_analytics_goals import _coherent_joint_matrix, _pmf

MARKETS = ("btts", "over_2_5", "home_over_1_5", "away_over_0_5")
ALPHAS = (0.0, 0.25, 0.50, 0.75, 1.0)
GRID = 14
MIN_TRAIN = 500
MIN_CALIBRATION = 150
MIN_TEST = 200
MIN_TRAIN_DAYS = 60
MIN_TRAIN_ACTIVE_DAYS = 30
MIN_HOLDOUT_DAYS = 14
MIN_LEAGUE_N = 50
MIN_LEAGUES = 5
EPS = 1e-15


def _day(ts):
    return ts.astimezone(timezone.utc).date()


def _outcomes(row):
    h, a = int(row["home_score"]), int(row["away_score"])
    return {"btts": int(h > 0 and a > 0),
            "over_2_5": int(h + a >= 3),
            "home_over_1_5": int(h >= 2),
            "away_over_0_5": int(a > 0)}


def _prediction(row, avg_home, avg_away):
    target = (row["p_home"], row["p_draw"], row["p_away"])
    sos, _ = _coherent_joint_matrix(
        lambda_home=row["sos_lambda_home"],
        lambda_away=row["sos_lambda_away"],
        target_1x2=target,
    )
    prior, _ = _coherent_joint_matrix(
        lambda_home=avg_home,
        lambda_away=avg_away,
        target_1x2=target,
    )
    h, a = int(row["home_score"]), int(row["away_score"])
    if h < 0 or a < 0 or h >= GRID or a >= GRID:
        raise ValueError("Observed score outside score grid")
    p0, p1 = prior[h][a], sos[h][a]
    return prior, sos, p0, p1


def _markets(grid):
    ret = {}
    ret["btts"] = sum(grid[h][a] for h in range(1, GRID)
                      for a in range(1, GRID))
    ret["over_2_5"] = sum(grid[h][a] for h in range(GRID)
                          for a in range(GRID) if h + a >= 3)
    ret["home_over_1_5"] = sum(grid[h][a] for h in range(2, GRID)
                               for a in range(GRID))
    ret["away_over_0_5"] = sum(grid[h][a] for h in range(GRID)
                              for a in range(1, GRID))
    return ret


def _blend_scores(prior, sos, alpha):
    """Mix coherent joint distributions, not separately tuned percentages."""
    base = _markets(prior)
    model = _markets(sos)
    return {k: (1 - alpha) * base[k] + alpha * model[k] for k in MARKETS}


def _paired_interval(entries):
    """Paired 95% day-block bootstrap; handles same-day dependence."""
    if not entries:
        return {"n": 0, "delta": None, "day_bootstrap_ci95": None}
    by_day = defaultdict(list)
    for day, delta in entries:
        by_day[day].append(delta)
    estimate = mean(delta for _, delta in entries)
    days = sorted(by_day)
    if len(days) < 8:
        return {"n": len(entries), "days": len(days),
                "delta": round(estimate, 6), "day_bootstrap_ci95": None}
    # Aggregate each day's count and sum, then bootstrap whole days.
    aggregates = [(sum(by_day[d]), len(by_day[d])) for d in days]
    rng = random.Random(20261019)
    reps = []
    for _ in range(400):
        chosen = [aggregates[rng.randrange(len(days))] for _ in days]
        reps.append(sum(v for v, _ in chosen) / sum(n for _, n in chosen))
    reps.sort()
    return {"n": len(entries), "days": len(days),
            "delta": round(estimate, 6),
            "day_bootstrap_ci95": [round(reps[9], 6), round(reps[390], 6)]}


def _date_range(rows):
    if not rows:
        return None
    dates = [_day(row["kickoff"]) for row in rows]
    return {"from": min(dates).isoformat(), "to": max(dates).isoformat(),
            "calendar_days": (max(dates) - min(dates)).days + 1,
            "days_with_fixtures": len(set(dates))}


def evaluate_temporal_rows(
    rows, *, calibration_days=21, test_days=21, historical_rows=None,
):
    """Train earlier -> tune on calendar calibration -> locked later test.

    When historical_rows is supplied, the training-only prior is estimated
    from actual verified FT scores *strictly before* calibration UTC day.
    No historical synthetic SOS probabilities are inferred. The entire
    available prospective forecast archive remains the calibration/test pool.
    """

    if calibration_days < MIN_HOLDOUT_DAYS or test_days < MIN_HOLDOUT_DAYS:
        raise ValueError("Calibration and test must cover >= 14 calendar days")
    ordered = sorted(rows, key=lambda r: (r["kickoff"], r["id"]))
    result = {
        "status": "SHADOW_NOT_QUALIFIED", "auto_publish": False,
        "rows": len(ordered), "reason": None,
        "markets": {}, "league_robustness": {},
    }
    if not ordered:
        result["reason"] = "NO_VERIFIED_SETTLED_SNAPSHOTS"
        return result
    # Fixed UTC-day boundaries prevent splitting same-day matches between folds.
    latest = _day(ordered[-1]["kickoff"])
    test_start = latest - timedelta(days=test_days - 1)
    calibration_start = test_start - timedelta(days=calibration_days)
    if historical_rows is None:
        train = [r for r in ordered if _day(r["kickoff"]) < calibration_start]
        train_source = "settled_prospective_snapshots"
    else:
        # Independently enforce causal cutoff even if a caller mistakenly
        # passes later matches. The training set contains only prior FT scores.
        train = sorted(
            (r for r in historical_rows
             if _day(r["kickoff"]) < calibration_start),
            key=lambda r: (r["kickoff"], r["id"]),
        )
        train_source = "historical_verified_ft_results"
    calibration = [r for r in ordered
                   if calibration_start <= _day(r["kickoff"]) < test_start]
    test = [r for r in ordered if _day(r["kickoff"]) >= test_start]
    result.update({
        "cutoffs": {"calibration_start_utc": calibration_start.isoformat(),
                    "test_start_utc": test_start.isoformat()},
        "train": {"n": len(train), "range": _date_range(train),
                  "source": train_source},
        "calibration": {"n": len(calibration), "range": _date_range(calibration)},
        "test": {"n": len(test), "range": _date_range(test)},
    })
    if (len(train) < MIN_TRAIN or len(calibration) < MIN_CALIBRATION
            or len(test) < MIN_TEST
            or not result["train"]["range"]
            or result["train"]["range"]["calendar_days"] < MIN_TRAIN_DAYS
            or result["train"]["range"]["days_with_fixtures"] < MIN_TRAIN_ACTIVE_DAYS
            or not result["calibration"]["range"]
            or result["calibration"]["range"]["days_with_fixtures"] < MIN_HOLDOUT_DAYS
            or not result["test"]["range"]
            or result["test"]["range"]["days_with_fixtures"] < MIN_HOLDOUT_DAYS):
        result["reason"] = "INSUFFICIENT_TEMPORAL_COVERAGE"
        return result

    avg_home = mean(int(r["home_score"]) for r in train)
    avg_away = mean(int(r["away_score"]) for r in train)
    base_rates = {name: mean(_outcomes(r)[name] for r in train)
                  for name in MARKETS}
    # A genuine exact-score benchmark is trained using only earlier scores,
    # without access to 1X2 forecasts or any calibration/test match.
    home_pmf = _pmf(avg_home, GRID)
    away_pmf = _pmf(avg_away, GRID)
    result["train_baseline"] = {
        "home_goals": round(avg_home, 5),
        "away_goals": round(avg_away, 5),
        "market_rates": {k: round(v, 5) for k, v in base_rates.items()},
    }

    def cached(source):
        valid, rejects = [], 0
        for row in source:
            try:
                prior, sos, p0, p1 = _prediction(row, avg_home, avg_away)
                h, a = int(row["home_score"]), int(row["away_score"])
                score_base = max(home_pmf[h] * away_pmf[a], EPS)
                valid.append((row, prior, sos, p0, p1, score_base))
            except (ValueError, TypeError, OverflowError, KeyError, IndexError):
                rejects += 1
        return valid, rejects

    calibratable, rejected_cal = cached(calibration)
    held_out, rejected_test = cached(test)
    result["eligible"] = {
        "calibration": len(calibratable), "calibration_rejected": rejected_cal,
        "test": len(held_out), "test_rejected": rejected_test,
    }
    if len(calibratable) < MIN_CALIBRATION or len(held_out) < MIN_TEST:
        result["reason"] = "INSUFFICIENT_VALID_CANDIDATES"
        return result

    # One parameter for entire distribution, chosen ONLY on calibration NLL.
    losses = {
        alpha: mean(-math.log(max((1-alpha)*p0 + alpha*p1, EPS))
                    for _, _, _, p0, p1, _ in calibratable)
        for alpha in ALPHAS
    }
    alpha = min(ALPHAS, key=lambda a: (losses[a], a))
    result["calibration_fit"] = {
        "sos_joint_weight": alpha, "objective": "joint_exact_score_nll",
        "grid_weights": list(ALPHAS),
        "calibration_loss": round(losses[alpha], 6),
        "calibration_candidate_n": len(calibratable),
    }
    all_deltas = {k: [] for k in MARKETS}
    league_deltas = defaultdict(lambda: defaultdict(list))
    exact_deltas = []
    for row, prior, sos, p0, p1, score_base in held_out:
        day = _day(row["kickoff"])
        truth = _outcomes(row)
        probs = _blend_scores(prior, sos, alpha)
        league = str(row["match__tournament_id"])
        for market in MARKETS:
            delta = ((probs[market]-truth[market])**2
                     - (base_rates[market]-truth[market])**2)
            all_deltas[market].append((day, delta))
            league_deltas[market][league].append((day, delta))
        actual_p = max((1-alpha)*p0 + alpha*p1, EPS)
        score_delta = -math.log(actual_p) + math.log(score_base)
        exact_deltas.append((day, score_delta))
        league_deltas["exact_score"][league].append((day, score_delta))

    score_result = _paired_interval(exact_deltas)
    result["exact_score"] = {
        **score_result,
        "baseline": "train_only_unconditional_independent_poisson",
        "metric": "joint_exact_score_log_loss_delta",
    }
    result["markets"] = {
        k: {**_paired_interval(entries),
            "metric": "brier_delta_vs_train_only_prevalence"}
        for k, entries in all_deltas.items()
    }
    for market, leagues in league_deltas.items():
        eligible_leagues = {
            name: v for name, v in leagues.items() if len(v) >= MIN_LEAGUE_N
        }
        losses_by_league = sorted(
            ((name, mean(d for _, d in vals), len(vals))
             for name, vals in eligible_leagues.items()),
            key=lambda x: -x[2],
        )
        n_worse = sum(delta > 0 for _, delta, _ in losses_by_league)
        metric = ("delta_log_loss" if market == "exact_score"
                  else "delta_brier")
        result["league_robustness"][market] = {
            "leagues_total": len(leagues),
            "leagues_with_50plus": len(losses_by_league),
            "leagues_worse_than_baseline": n_worse,
            "top_leagues": [{"tournament_id": label, "n": n,
                             metric: round(delta, 6)}
                            for label, delta, n in losses_by_league[:12]],
        }
        # Strict evidence only, not approval or auto-publication.
        metric_result = (result["exact_score"] if market == "exact_score"
                         else result["markets"][market])
        ci = metric_result["day_bootstrap_ci95"]
        robust = (len(losses_by_league) >= MIN_LEAGUES
                  and n_worse * 3 <= len(losses_by_league))
        metric_result["evidence"] = (
            "PASS_SHADOW_GATE" if alpha > 0 and ci and ci[1] < 0 and robust
            else "INSUFFICIENT_EVIDENCE"
        )
    result["reason"] = "TEMPORAL_EVIDENCE_REQUIRES_PROSPECTIVE_CONFIRMATION"
    return result
