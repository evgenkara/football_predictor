"""Deterministic, cutoff-safe *shadow* goal-distribution arithmetic.

This is a candidate projection of existing 1X2 and existing goal lambdas,
not a trained or qualified goal-market model. NEVER publish the derived
totals, BTTS or scoreline probabilities as PRO until a prospective
out-of-time calibration gate approves them.
"""
from __future__ import annotations

import math


class UnavailableGoalProjection(ValueError):
    pass


def _poisson(lambda_goals: float, max_goals: int = 20) -> list[float]:
    if not math.isfinite(lambda_goals) or not 0.2 <= lambda_goals <= 5.0:
        raise UnavailableGoalProjection("EXPECTED_GOALS_OUTSIDE_SUPPORTED_RANGE")
    values = [math.exp(-lambda_goals)]
    for n in range(1, max_goals + 1):
        values.append(values[-1] * lambda_goals / n)
    if 1 - math.fsum(values) > 1e-8:
        raise UnavailableGoalProjection("EXCESSIVE_SCORE_TAIL")
    norm = math.fsum(values)
    return [item / norm for item in values]


def coherent_goal_projection(*, p_home, p_draw, p_away,
                             lambda_home, lambda_away) -> dict:
    """KL-minimal adjustment of a goal grid to a trusted 1X2 vector.

    The constrained adjustment multiplies each score cell by a factor
    based on H/D/A and then normalizes. By construction all derived
    markets refer to the exact SAME normalized score distribution.
    Numerical coherence is not evidence of empirical forecast skill.
    """
    target = (p_home, p_draw, p_away)
    if not all(type(p) in (float, int) and math.isfinite(p) and p > 0
               for p in target):
        raise UnavailableGoalProjection("INVALID_1X2_VECTOR")
    if abs(math.fsum(target) - 1) > 1e-6:
        raise UnavailableGoalProjection("1X2_DOES_NOT_SUM_TO_ONE")

    h = _poisson(float(lambda_home))
    a = _poisson(float(lambda_away))
    grid = [[hi * aj for aj in a] for hi in h]
    groups = [
        math.fsum(v for i, row in enumerate(grid)
                  for j, v in enumerate(row)
                  if (i > j) == (g == 0) and (i == j) == (g == 1)
                  and (i < j) == (g == 2))
        for g in range(3)
    ]
    if min(groups) < 1e-10:
        raise UnavailableGoalProjection("DEGENERATE_BASE_SCORE_GRID")
    adjusted = []
    for i, row in enumerate(grid):
        adjusted.append([
            v * (target[0] / groups[0] if i > j
                 else target[1] / groups[1] if i == j
                 else target[2] / groups[2])
            for j, v in enumerate(row)
        ])
    norm = math.fsum(v for row in adjusted for v in row)
    adjusted = [[v / norm for v in row] for row in adjusted]

    def prob(test):
        return math.fsum(v for i, row in enumerate(adjusted)
                         for j, v in enumerate(row) if test(i, j))

    totals = {}
    for threshold in (0.5, 1.5, 2.5, 3.5, 4.5):
        needed = int(threshold + .5)
        over = prob(lambda i, j: i + j >= needed)
        totals[str(threshold)] = {"over": over, "under": 1 - over}
    team_totals = {}
    for team, idx in (("home", 0), ("away", 1)):
        team_totals[team] = {}
        for threshold in (0.5, 1.5, 2.5):
            needed = int(threshold + .5)
            over = prob(lambda i, j: (i, j)[idx] >= needed)
            team_totals[team][str(threshold)] = {"over": over, "under": 1 - over}

    scores = sorted(
        ({"home": i, "away": j, "probability": v}
         for i, row in enumerate(adjusted) for j, v in enumerate(row)),
        key=lambda r: (-r["probability"], r["home"], r["away"]),
    )
    top = scores[:5]
    return {
        "status": "SHADOW_NOT_VALIDATED",
        "method": "KL_PROJECTED_INDEPENDENT_POISSON_V1",
        "outcome": {
            "home": prob(lambda i, j: i > j),
            "draw": prob(lambda i, j: i == j),
            "away": prob(lambda i, j: i < j),
        },
        "btts": {"yes": prob(lambda i, j: i > 0 and j > 0)},
        "totals": totals,
        "team_totals": team_totals,
        "exact_score": top,
        "exact_score_other": max(0.0, 1 - math.fsum(x["probability"] for x in top)),
        "expected_goals": {
            "home": math.fsum(i * math.fsum(row) for i, row in enumerate(adjusted)),
            "away": math.fsum(
                j * math.fsum(row[j] for row in adjusted)
                for j in range(len(adjusted[0]))
            ),
        },
    }


def shadow_projection_from_snapshot(snapshot) -> dict:
    """Use only stored model features; no provider HTTP or postmatch facts."""
    if (snapshot.data_cutoff >= snapshot.kickoff
            or snapshot.generated_at >= snapshot.kickoff
            or snapshot.artifact_fit_cutoff > snapshot.generated_at):
        raise UnavailableGoalProjection("INVALID_PREMATCH_CUTOFF")
    return coherent_goal_projection(
        p_home=snapshot.p_home,
        p_draw=snapshot.p_draw,
        p_away=snapshot.p_away,
        lambda_home=snapshot.sos_lambda_home,
        lambda_away=snapshot.sos_lambda_away,
    )
