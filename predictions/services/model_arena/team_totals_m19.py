"""M19 Team Totals settlement and Poisson valuation.

API-Football semantics:

- bet id=16: Total - Home
- bet id=17: Total - Away

Normalized outcomes:
- HOME_OVER
- HOME_UNDER
- AWAY_OVER
- AWAY_UNDER

Initial M19 universe:
- lines 0.5, 1.0, 1.5, 2.0, 2.5
- no quarter lines
"""

from __future__ import annotations

from dataclasses import dataclass
from math import exp, isclose, isfinite


WIN = "WIN"
PUSH = "PUSH"
LOSS = "LOSS"

SETTLEMENT_STATES = (
    WIN,
    PUSH,
    LOSS,
)

VALID_OUTCOMES = {
    "HOME_OVER",
    "HOME_UNDER",
    "AWAY_OVER",
    "AWAY_UNDER",
}


@dataclass(frozen=True)
class TeamTotalSettlement:
    outcome: str
    team: str
    side: str
    line: float
    team_goals: int
    result: str
    profit_units: float


@dataclass(frozen=True)
class TeamTotalEvaluation:
    outcome: str
    team: str
    side: str
    line: float
    lambda_home: float
    lambda_away: float
    lambda_team: float
    decimal_odds: float

    p_win: float
    p_push: float
    p_loss: float

    fair_odds: float
    expected_profit_units: float
    expected_return: float

    @property
    def expected_roi(self) -> float:
        return self.expected_profit_units

    @property
    def probabilities(self) -> dict[str, float]:
        return {
            WIN: self.p_win,
            PUSH: self.p_push,
            LOSS: self.p_loss,
        }


def parse_outcome(
    outcome: str,
) -> tuple[str, str]:
    outcome = str(
        outcome
    ).upper()

    if outcome not in VALID_OUTCOMES:
        raise ValueError(
            f"Invalid Team Totals outcome: {outcome}"
        )

    team, side = outcome.split(
        "_",
        1,
    )

    return team, side


def validate_line(
    line: float,
) -> float:
    line = float(
        line
    )

    if (
        not isfinite(line)
        or line < 0.0
    ):
        raise ValueError(
            "Team total line must be finite and >= 0"
        )

    doubled = line * 2.0

    if not isclose(
        doubled,
        round(doubled),
        abs_tol=1e-9,
    ):
        raise ValueError(
            "M19 supports integer/half Team Total lines only"
        )

    return (
        round(doubled)
        / 2.0
    )


def validate_lambda(
    value: float,
    name: str,
) -> float:
    value = float(
        value
    )

    if (
        not isfinite(value)
        or value < 0.0
    ):
        raise ValueError(
            f"{name} must be finite and >= 0"
        )

    return value


def settlement_profit(
    result: str,
    decimal_odds: float,
) -> float:
    odds = float(
        decimal_odds
    )

    if (
        not isfinite(odds)
        or odds <= 1.0
    ):
        raise ValueError(
            "Decimal odds must be finite and > 1"
        )

    if result == WIN:
        return odds - 1.0

    if result == PUSH:
        return 0.0

    if result == LOSS:
        return -1.0

    raise ValueError(
        f"Invalid settlement result: {result}"
    )


def settle_team_total(
    *,
    outcome: str,
    line: float,
    home_goals: int,
    away_goals: int,
    decimal_odds: float,
) -> TeamTotalSettlement:
    team, side = parse_outcome(
        outcome
    )

    line = validate_line(
        line
    )

    home_goals = int(
        home_goals
    )
    away_goals = int(
        away_goals
    )

    if (
        home_goals < 0
        or away_goals < 0
    ):
        raise ValueError(
            "Goals must be >= 0"
        )

    team_goals = (
        home_goals
        if team == "HOME"
        else away_goals
    )

    if side == "OVER":
        if team_goals > line:
            result = WIN
        elif team_goals == line:
            result = PUSH
        else:
            result = LOSS

    elif side == "UNDER":
        if team_goals < line:
            result = WIN
        elif team_goals == line:
            result = PUSH
        else:
            result = LOSS

    else:
        raise RuntimeError(
            f"Unexpected side: {side}"
        )

    return TeamTotalSettlement(
        outcome=str(
            outcome
        ).upper(),
        team=team,
        side=side,
        line=line,
        team_goals=team_goals,
        result=result,
        profit_units=settlement_profit(
            result,
            decimal_odds,
        ),
    )


def poisson_pmf(
    lam: float,
    goals: int,
) -> float:
    lam = validate_lambda(
        lam,
        "Poisson lambda",
    )

    goals = int(
        goals
    )

    if goals < 0:
        return 0.0

    probability = exp(
        -lam
    )

    for k in range(
        1,
        goals + 1,
    ):
        probability *= (
            lam
            / float(k)
        )

    return float(
        probability
    )


def poisson_cdf(
    lam: float,
    goals: int,
) -> float:
    lam = validate_lambda(
        lam,
        "Poisson lambda",
    )

    goals = int(
        goals
    )

    if goals < 0:
        return 0.0

    probability = exp(
        -lam
    )

    total = probability

    for k in range(
        1,
        goals + 1,
    ):
        probability *= (
            lam
            / float(k)
        )

        total += probability

    return min(
        1.0,
        max(
            0.0,
            float(total),
        ),
    )


def team_total_state_probabilities(
    *,
    lambda_home: float,
    lambda_away: float,
    outcome: str,
    line: float,
) -> dict[str, float]:
    lambda_home = validate_lambda(
        lambda_home,
        "lambda_home",
    )

    lambda_away = validate_lambda(
        lambda_away,
        "lambda_away",
    )

    team, side = parse_outcome(
        outcome
    )

    line = validate_line(
        line
    )

    lam = (
        lambda_home
        if team == "HOME"
        else lambda_away
    )

    floor_line = int(
        line
    )

    integer_line = isclose(
        line,
        float(floor_line),
        abs_tol=1e-9,
    )

    if integer_line:
        p_equal = poisson_pmf(
            lam,
            floor_line,
        )

        p_below = poisson_cdf(
            lam,
            floor_line - 1,
        )

        p_above = max(
            0.0,
            1.0
            - poisson_cdf(
                lam,
                floor_line,
            ),
        )

        if side == "OVER":
            probabilities = {
                WIN: p_above,
                PUSH: p_equal,
                LOSS: p_below,
            }
        else:
            probabilities = {
                WIN: p_below,
                PUSH: p_equal,
                LOSS: p_above,
            }

    else:
        # Example:
        # line 1.5
        # UNDER wins at 0/1
        # OVER wins at 2+
        p_under = poisson_cdf(
            lam,
            floor_line,
        )

        p_over = max(
            0.0,
            1.0 - p_under,
        )

        if side == "OVER":
            probabilities = {
                WIN: p_over,
                PUSH: 0.0,
                LOSS: p_under,
            }
        else:
            probabilities = {
                WIN: p_under,
                PUSH: 0.0,
                LOSS: p_over,
            }

    total = sum(
        probabilities.values()
    )

    if not isclose(
        total,
        1.0,
        abs_tol=1e-10,
    ):
        raise RuntimeError(
            "Team Totals probability mass mismatch"
        )

    return probabilities


def team_total_expected_profit(
    probabilities: dict[str, float],
    decimal_odds: float,
) -> float:
    odds = float(
        decimal_odds
    )

    if (
        not isfinite(odds)
        or odds <= 1.0
    ):
        raise ValueError(
            "Decimal odds must be finite and > 1"
        )

    for state in SETTLEMENT_STATES:
        if state not in probabilities:
            raise ValueError(
                f"Missing probability state: {state}"
            )

    values = {
        state: float(
            probabilities[state]
        )
        for state in SETTLEMENT_STATES
    }

    if any(
        (
            not isfinite(value)
            or value < 0.0
        )
        for value in values.values()
    ):
        raise ValueError(
            "Invalid Team Totals probabilities"
        )

    if not isclose(
        sum(values.values()),
        1.0,
        abs_tol=1e-8,
    ):
        raise ValueError(
            "Team Totals probabilities must sum to one"
        )

    return (
        values[WIN]
        * (odds - 1.0)
        - values[LOSS]
    )


def team_total_fair_odds(
    probabilities: dict[str, float],
) -> float:
    p_win = float(
        probabilities.get(
            WIN,
            0.0,
        )
    )

    p_push = float(
        probabilities.get(
            PUSH,
            0.0,
        )
    )

    p_loss = float(
        probabilities.get(
            LOSS,
            0.0,
        )
    )

    if any(
        (
            not isfinite(value)
            or value < 0.0
        )
        for value in (
            p_win,
            p_push,
            p_loss,
        )
    ):
        raise ValueError(
            "Invalid Team Totals probabilities"
        )

    if not isclose(
        p_win + p_push + p_loss,
        1.0,
        abs_tol=1e-8,
    ):
        raise ValueError(
            "Team Totals probabilities must sum to one"
        )

    if p_win <= 0.0:
        return float(
            "inf"
        )

    # Break-even:
    #
    # p_win * (odds - 1) - p_loss = 0
    #
    # odds = 1 + p_loss / p_win
    return (
        1.0
        + p_loss
        / p_win
    )


def evaluate_team_total(
    *,
    lambda_home: float,
    lambda_away: float,
    outcome: str,
    line: float,
    decimal_odds: float,
) -> TeamTotalEvaluation:
    lambda_home = validate_lambda(
        lambda_home,
        "lambda_home",
    )

    lambda_away = validate_lambda(
        lambda_away,
        "lambda_away",
    )

    team, side = parse_outcome(
        outcome
    )

    line = validate_line(
        line
    )

    probabilities = (
        team_total_state_probabilities(
            lambda_home=lambda_home,
            lambda_away=lambda_away,
            outcome=outcome,
            line=line,
        )
    )

    fair_odds = (
        team_total_fair_odds(
            probabilities
        )
    )

    expected_profit = (
        team_total_expected_profit(
            probabilities,
            decimal_odds,
        )
    )

    lambda_team = (
        lambda_home
        if team == "HOME"
        else lambda_away
    )

    return TeamTotalEvaluation(
        outcome=str(
            outcome
        ).upper(),
        team=team,
        side=side,
        line=line,
        lambda_home=lambda_home,
        lambda_away=lambda_away,
        lambda_team=lambda_team,
        decimal_odds=float(
            decimal_odds
        ),
        p_win=probabilities[
            WIN
        ],
        p_push=probabilities[
            PUSH
        ],
        p_loss=probabilities[
            LOSS
        ],
        fair_odds=fair_odds,
        expected_profit_units=(
            expected_profit
        ),
        expected_return=(
            1.0
            + expected_profit
        ),
    )
