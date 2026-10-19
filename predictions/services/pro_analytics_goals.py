"""PRO Analytics 2.0: coherent PREMATCH goal-family candidate.

SHADOW-ONLY. Do not publish this distribution until out-of-time calibration
and validation confirm it is appropriate for production markets.
No HTTP, DB reads, odds lookups or mutable state.
"""
from __future__ import annotations

import math


def _pmf(lam: float, cap: int) -> list[float]:
    if not math.isfinite(lam) or lam < 0 or lam > 15:
        raise ValueError("Expected goals must be finite and within [0, 15]")
    values = [math.exp(-lam)]
    for goal in range(1, cap):
        values.append(values[-1] * lam / goal)
    values.append(max(0.0, 1.0 - sum(values)))  # last bin represents cap+
    return values


def _coherent_joint_matrix(
    *,
    lambda_home: float,
    lambda_away: float,
    target_1x2: tuple[float, float, float],
    goal_cap: int = 14,
) -> tuple[list[list[float]], float]:
    """Disjoint-outcome reweighting over one joint matrix; no future data."""
    if not 8 <= goal_cap <= 30:
        raise ValueError("Invalid score grid size")
    ph, px, pa = tuple(float(x) for x in target_1x2)
    if (not all(math.isfinite(x) and x > 0 for x in (ph, px, pa))
            or abs(ph + px + pa - 1.0) > 1e-6):
        raise ValueError("Invalid calibrated 1X2 input")
    home_pmf = _pmf(float(lambda_home), goal_cap)
    away_pmf = _pmf(float(lambda_away), goal_cap)
    tail = 1 - sum(home_pmf[:goal_cap]) * sum(away_pmf[:goal_cap])
    if tail > 1e-5:
        raise ValueError("Exact-score tail exceeds certified truncation limit")
    raw = [[home_pmf[i] * away_pmf[j] for j in range(goal_cap)]
           for i in range(goal_cap)]
    den = [0.0, 0.0, 0.0]
    for i in range(goal_cap):
        for j in range(goal_cap):
            den[0 if i > j else 1 if i == j else 2] += raw[i][j]
    if any(x <= 0 for x in den):
        raise ValueError("Outcome region has no support")
    factors = (ph / den[0], px / den[1], pa / den[2])
    grid = [[raw[i][j] * factors[0 if i > j else 1 if i == j else 2]
             for j in range(goal_cap)] for i in range(goal_cap)]
    return grid, tail


def exact_score_probability(
    *, lambda_home: float, lambda_away: float,
    target_1x2: tuple[float, float, float],
    home_goals: int, away_goals: int, goal_cap: int = 14,
) -> float:
    """Scoring-only helper for observed exact score; never uses actual in model."""
    if (not isinstance(home_goals, int) or isinstance(home_goals, bool)
            or not isinstance(away_goals, int) or isinstance(away_goals, bool)
            or home_goals < 0 or away_goals < 0):
        raise ValueError("Scores must be nonnegative integers")
    grid, _ = _coherent_joint_matrix(
        lambda_home=lambda_home, lambda_away=lambda_away,
        target_1x2=target_1x2, goal_cap=goal_cap,
    )
    if home_goals >= goal_cap or away_goals >= goal_cap:
        raise ValueError("Observed score lies beyond certified grid")
    return grid[home_goals][away_goals]


def coherent_goal_market_candidate(
    *,
    lambda_home: float,
    lambda_away: float,
    target_1x2: tuple[float, float, float],
    goal_cap: int = 14,
) -> dict:
    """Coherent SHADOW market family; candidate not empirically qualified."""
    grid, tail = _coherent_joint_matrix(
        lambda_home=lambda_home, lambda_away=lambda_away,
        target_1x2=target_1x2, goal_cap=goal_cap,
    )
    ph, px, pa = tuple(float(x) for x in target_1x2)
    totals = {
        f"over_{threshold}.5": sum(
            grid[i][j] for i in range(goal_cap) for j in range(goal_cap)
            if i + j >= threshold + 1
        )
        for threshold in (0, 1, 2, 3, 4)
    }
    team_totals = {
        side: {
            f"over_{threshold}.5": sum(
                grid[i][j] for i in range(goal_cap) for j in range(goal_cap)
                if (i if side == "home" else j) >= threshold + 1
            )
            for threshold in (0, 1, 2)
        }
        for side in ("home", "away")
    }
    scores = sorted(
        ((i, j, grid[i][j]) for i in range(goal_cap)
         for j in range(goal_cap)),
        key=lambda item: (-item[2], item[0], item[1]),
    )
    top = scores[:5]
    return {
        "status": "SHADOW_NOT_QUALIFIED",
        "goal_model": "independent_poisson_1x2_region_reweighted_candidate_v1",
        "prematch_only": True,
        "one_x_two": {"home": ph, "draw": px, "away": pa},
        "btts_yes": sum(grid[i][j] for i in range(1, goal_cap)
                        for j in range(1, goal_cap)),
        "total_over": totals,
        "team_total_over": team_totals,
        "exact_score_top5": [{"home": i, "away": j, "p": p}
                             for i, j, p in top],
        "exact_score_other": max(0.0, 1.0 - sum(x[2] for x in top)),
        "truncated_tail_unconditioned": tail,
    }
