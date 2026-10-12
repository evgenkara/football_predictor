"""Asian Handicap primitives for Magicscore M18.

API-Football pre-match bet id=4 exposes a HOME handicap axis.

Example provider pair::

    Home -1.25
    Away -1.25

means:

    HOME -1.25
    AWAY +1.25

The provider line therefore stays unchanged in the normalized market
inventory, while settlement/model code converts it to the effective
handicap of the selected side.

This module is intentionally independent from training/prospective code.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import exp, isclose, isfinite


WIN = "WIN"
HALF_WIN = "HALF_WIN"
PUSH = "PUSH"
HALF_LOSS = "HALF_LOSS"
LOSS = "LOSS"

SETTLEMENT_STATES = (
    WIN,
    HALF_WIN,
    PUSH,
    HALF_LOSS,
    LOSS,
)

_VALID_SIDES = {
    "HOME",
    "AWAY",
}


@dataclass(frozen=True)
class AsianHandicapSettlement:
    side: str
    provider_line: float
    effective_handicap: float
    component_handicaps: tuple[float, ...]
    component_results: tuple[str, ...]
    result: str
    profit_units: float


def _quarter_index(value: float) -> int:
    """Return exact quarter-line integer index, e.g. -0.75 -> -3."""
    number = float(value)

    scaled = number * 4.0
    rounded = round(scaled)

    if not isclose(
        scaled,
        rounded,
        abs_tol=1e-9,
    ):
        raise ValueError(
            "Asian Handicap line must be a multiple of 0.25"
        )

    if abs(number) > 100:
        raise ValueError(
            "Asian Handicap line outside supported range"
        )

    return int(rounded)


def effective_handicap(
    side: str,
    provider_line: float,
) -> float:
    """Convert API-Football HOME-axis line to selected-side handicap."""
    side = str(side).upper()

    if side not in _VALID_SIDES:
        raise ValueError(
            f"Unsupported Asian Handicap side: {side!r}"
        )

    line = _quarter_index(
        provider_line
    ) / 4.0

    if side == "HOME":
        return line

    return -line


def split_handicap(
    handicap: float,
) -> tuple[float, ...]:
    """Split quarter handicaps into their two adjacent half-lines.

    Examples:
        -0.25 -> (-0.5, 0.0)
        +0.25 -> (0.0, +0.5)
        -0.75 -> (-1.0, -0.5)
        +0.75 -> (+0.5, +1.0)

    Integer and half-goal lines remain single-component bets.
    """
    index = _quarter_index(
        handicap
    )

    # Integer / half lines:
    # index divisible by 2.
    if index % 2 == 0:
        return (
            index / 4.0,
        )

    lower = (
        index - 1
    ) / 4.0

    upper = (
        index + 1
    ) / 4.0

    return (
        lower,
        upper,
    )


def _component_result(
    selected_goal_difference: int,
    handicap: float,
) -> str:
    adjusted = (
        float(selected_goal_difference)
        + float(handicap)
    )

    if adjusted > 1e-9:
        return WIN

    if adjusted < -1e-9:
        return LOSS

    return PUSH


def combine_component_results(
    results: tuple[str, ...],
) -> str:
    """Convert one/two component settlements to AH settlement state."""
    if not results:
        raise ValueError(
            "Asian Handicap settlement has no components"
        )

    if len(results) == 1:
        result = results[0]

        if result not in {
            WIN,
            PUSH,
            LOSS,
        }:
            raise ValueError(
                f"Invalid component result: {result!r}"
            )

        return result

    if len(results) != 2:
        raise ValueError(
            "Asian Handicap supports at most two components"
        )

    ordered = tuple(
        sorted(results)
    )

    if ordered == (
        WIN,
        WIN,
    ):
        return WIN

    if set(results) == {
        PUSH,
        WIN,
    }:
        return HALF_WIN

    if ordered == (
        PUSH,
        PUSH,
    ):
        return PUSH

    if set(results) == {
        LOSS,
        PUSH,
    }:
        return HALF_LOSS

    if ordered == (
        LOSS,
        LOSS,
    ):
        return LOSS

    # WIN + LOSS should not occur for valid adjacent quarter-lines.
    raise ValueError(
        "Impossible Asian Handicap component combination: "
        f"{results!r}"
    )


def settlement_profit(
    result: str,
    decimal_odds: float,
) -> float:
    """Flat-stake P/L for one unit at decimal odds."""
    odds = float(
        decimal_odds
    )

    if odds <= 1.0:
        raise ValueError(
            "Decimal odds must be greater than 1"
        )

    if result == WIN:
        return odds - 1.0

    if result == HALF_WIN:
        return (
            odds - 1.0
        ) / 2.0

    if result == PUSH:
        return 0.0

    if result == HALF_LOSS:
        return -0.5

    if result == LOSS:
        return -1.0

    raise ValueError(
        f"Unsupported settlement result: {result!r}"
    )


def settle_asian_handicap(
    *,
    side: str,
    provider_line: float,
    home_goals: int,
    away_goals: int,
    decimal_odds: float,
) -> AsianHandicapSettlement:
    """Settle an API-Football Asian Handicap selection."""
    side = str(side).upper()

    if side not in _VALID_SIDES:
        raise ValueError(
            f"Unsupported Asian Handicap side: {side!r}"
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
            "Goals cannot be negative"
        )

    handicap = effective_handicap(
        side,
        provider_line,
    )

    components = split_handicap(
        handicap
    )

    if side == "HOME":
        selected_goal_difference = (
            home_goals
            - away_goals
        )
    else:
        selected_goal_difference = (
            away_goals
            - home_goals
        )

    component_results = tuple(
        _component_result(
            selected_goal_difference,
            component,
        )
        for component in components
    )

    result = combine_component_results(
        component_results
    )

    return AsianHandicapSettlement(
        side=side,
        provider_line=float(
            provider_line
        ),
        effective_handicap=handicap,
        component_handicaps=components,
        component_results=component_results,
        result=result,
        profit_units=settlement_profit(
            result,
            decimal_odds,
        ),
    )



@dataclass(frozen=True)
class AsianHandicapEvaluation:
    """Poisson valuation of one Asian Handicap selection."""

    lambda_home: float
    lambda_away: float
    side: str
    provider_line: float
    effective_handicap: float
    decimal_odds: float

    p_win: float
    p_half_win: float
    p_push: float
    p_half_loss: float
    p_loss: float

    expected_profit_units: float
    expected_return: float
    fair_odds: float

    @property
    def expected_roi(self) -> float:
        """Flat one-unit stake ROI as a fraction."""
        return self.expected_profit_units

    @property
    def probabilities(self) -> dict[str, float]:
        return {
            WIN: self.p_win,
            HALF_WIN: self.p_half_win,
            PUSH: self.p_push,
            HALF_LOSS: self.p_half_loss,
            LOSS: self.p_loss,
        }


def _validate_lambda(
    value: float,
    name: str,
) -> float:
    value = float(value)

    if not isfinite(value):
        raise ValueError(
            f"{name} must be finite"
        )

    if value < 0.0:
        raise ValueError(
            f"{name} must be >= 0"
        )

    return value


def _poisson_support(
    lam: float,
    *,
    tail_tolerance: float = 1e-12,
    max_goals: int = 200,
) -> tuple[float, ...]:
    """Finite Poisson PMF with negligible omitted upper tail.

    Uses the stable recurrence:

        P(0) = exp(-lambda)
        P(k) = P(k-1) * lambda / k

    The resulting score grid is renormalized later after combining
    HOME/AWAY distributions.
    """
    lam = _validate_lambda(
        lam,
        "Poisson lambda",
    )

    tolerance = float(
        tail_tolerance
    )

    if (
        not isfinite(tolerance)
        or tolerance <= 0.0
        or tolerance >= 1.0
    ):
        raise ValueError(
            "tail_tolerance must be between 0 and 1"
        )

    max_goals = int(
        max_goals
    )

    if max_goals < 1:
        raise ValueError(
            "max_goals must be positive"
        )

    first = exp(
        -lam
    )

    probabilities = [
        first
    ]

    cumulative = first

    goals = 0

    while (
        cumulative
        < 1.0 - tolerance
    ):
        goals += 1

        if goals > max_goals:
            raise RuntimeError(
                "Poisson support did not converge "
                f"within {max_goals} goals"
            )

        previous = probabilities[
            -1
        ]

        probability = (
            previous
            * lam
            / float(goals)
        )

        probabilities.append(
            probability
        )

        cumulative += probability

    return tuple(
        probabilities
    )


def asian_handicap_state_probabilities(
    *,
    lambda_home: float,
    lambda_away: float,
    side: str,
    provider_line: float,
    tail_tolerance: float = 1e-12,
) -> dict[str, float]:
    """Return Poisson probability mass for all five AH states.

    Probabilities are generated from the independent M2b-style
    home/away Poisson score distribution.

    API-Football line semantics are handled through
    ``effective_handicap`` before settlement.
    """
    lambda_home = _validate_lambda(
        lambda_home,
        "lambda_home",
    )

    lambda_away = _validate_lambda(
        lambda_away,
        "lambda_away",
    )

    side = str(
        side
    ).upper()

    handicap = effective_handicap(
        side,
        provider_line,
    )

    components = split_handicap(
        handicap
    )

    home_pmf = _poisson_support(
        lambda_home,
        tail_tolerance=tail_tolerance,
    )

    away_pmf = _poisson_support(
        lambda_away,
        tail_tolerance=tail_tolerance,
    )

    probabilities = {
        WIN: 0.0,
        HALF_WIN: 0.0,
        PUSH: 0.0,
        HALF_LOSS: 0.0,
        LOSS: 0.0,
    }

    included_mass = 0.0

    for home_goals, p_home in enumerate(
        home_pmf
    ):
        for away_goals, p_away in enumerate(
            away_pmf
        ):
            probability = (
                p_home
                * p_away
            )

            if probability <= 0.0:
                continue

            included_mass += probability

            if side == "HOME":
                selected_difference = (
                    home_goals
                    - away_goals
                )
            else:
                selected_difference = (
                    away_goals
                    - home_goals
                )

            component_results = tuple(
                _component_result(
                    selected_difference,
                    component,
                )
                for component in components
            )

            result = (
                combine_component_results(
                    component_results
                )
            )

            probabilities[
                result
            ] += probability

    if included_mass <= 0.0:
        raise RuntimeError(
            "Poisson score distribution has zero mass"
        )

    # Only a tiny controlled upper tail is omitted.
    # Normalize it away so the returned state vector sums exactly to one.
    probabilities = {
        state: value / included_mass
        for state, value
        in probabilities.items()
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
            "Asian Handicap probability mass does not sum to one"
        )

    return probabilities


def asian_handicap_expected_profit(
    probabilities: dict[str, float],
    decimal_odds: float,
) -> float:
    """Expected flat-stake profit for an AH state distribution."""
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

    missing = (
        set(SETTLEMENT_STATES)
        - set(probabilities)
    )

    if missing:
        raise ValueError(
            "Missing Asian Handicap probability states: "
            f"{sorted(missing)}"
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
            "Invalid Asian Handicap probabilities"
        )

    total = sum(
        values.values()
    )

    if not isclose(
        total,
        1.0,
        abs_tol=1e-8,
    ):
        raise ValueError(
            "Asian Handicap probabilities must sum to one"
        )

    return sum(
        values[state]
        * settlement_profit(
            state,
            odds,
        )
        for state in SETTLEMENT_STATES
    )


def asian_handicap_fair_odds(
    probabilities: dict[str, float],
) -> float:
    """Break-even decimal odds implied by the AH state distribution.

    For a one-unit stake:

        EV =
            (P_WIN + 0.5 * P_HALF_WIN) * (odds - 1)
            - (P_LOSS + 0.5 * P_HALF_LOSS)

    PUSH contributes zero.

    Solve EV = 0 for ``odds``.
    """
    values = {
        state: float(
            probabilities.get(
                state,
                0.0,
            )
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
            "Invalid Asian Handicap probabilities"
        )

    total = sum(
        values.values()
    )

    if not isclose(
        total,
        1.0,
        abs_tol=1e-8,
    ):
        raise ValueError(
            "Asian Handicap probabilities must sum to one"
        )

    winning_return_weight = (
        values[WIN]
        + 0.5
        * values[HALF_WIN]
    )

    losing_stake_weight = (
        values[LOSS]
        + 0.5
        * values[HALF_LOSS]
    )

    if winning_return_weight <= 0.0:
        return float(
            "inf"
        )

    return (
        1.0
        + losing_stake_weight
        / winning_return_weight
    )


def evaluate_asian_handicap(
    *,
    lambda_home: float,
    lambda_away: float,
    side: str,
    provider_line: float,
    decimal_odds: float,
    tail_tolerance: float = 1e-12,
) -> AsianHandicapEvaluation:
    """Evaluate one bookmaker AH quote using M2b-style Poisson lambdas."""
    lambda_home = _validate_lambda(
        lambda_home,
        "lambda_home",
    )

    lambda_away = _validate_lambda(
        lambda_away,
        "lambda_away",
    )

    side = str(
        side
    ).upper()

    probabilities = (
        asian_handicap_state_probabilities(
            lambda_home=lambda_home,
            lambda_away=lambda_away,
            side=side,
            provider_line=provider_line,
            tail_tolerance=tail_tolerance,
        )
    )

    expected_profit = (
        asian_handicap_expected_profit(
            probabilities,
            decimal_odds,
        )
    )

    fair_odds = (
        asian_handicap_fair_odds(
            probabilities
        )
    )

    return AsianHandicapEvaluation(
        lambda_home=lambda_home,
        lambda_away=lambda_away,
        side=side,
        provider_line=float(
            provider_line
        ),
        effective_handicap=effective_handicap(
            side,
            provider_line,
        ),
        decimal_odds=float(
            decimal_odds
        ),
        p_win=probabilities[
            WIN
        ],
        p_half_win=probabilities[
            HALF_WIN
        ],
        p_push=probabilities[
            PUSH
        ],
        p_half_loss=probabilities[
            HALF_LOSS
        ],
        p_loss=probabilities[
            LOSS
        ],
        expected_profit_units=expected_profit,
        expected_return=(
            1.0
            + expected_profit
        ),
        fair_odds=fair_odds,
    )
