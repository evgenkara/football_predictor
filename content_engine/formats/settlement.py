"""Deterministic settlement of pre-selected, supported pre-match signals."""

from dataclasses import dataclass


class UnsupportedSettlementMarket(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class SettledSignal:
    market: str
    label: str
    probability: float
    outcome_status: str
    selection: str
    line: str | None


def settle_selection(*, market, selection, line, home_score, away_score):
    for name, value in (("home_score", home_score), ("away_score", away_score)):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"{name} must be a non-negative integer.")
    if market == "match_result":
        actual = (
            "home"
            if home_score > away_score
            else "away"
            if away_score > home_score
            else "draw"
        )
        if selection not in {"home", "draw", "away"}:
            raise ValueError("Invalid 1X2 selection.")
        return selection == actual
    if market == "both_teams_to_score":
        if selection not in {"yes", "no"}:
            raise ValueError("Invalid BTTS selection.")
        actual = "yes" if home_score > 0 and away_score > 0 else "no"
        return selection == actual
    if market == "total_goals":
        if (
            selection not in {"over", "under"}
            or not isinstance(line, str)
            or not line.endswith(".5")
        ):
            raise ValueError("Total goals settlement requires a half-goal line.")
        try:
            threshold = float(line)
        except ValueError as exc:
            raise ValueError("Total goals line must be numeric.") from exc
        total = home_score + away_score
        return total > threshold if selection == "over" else total < threshold
    raise UnsupportedSettlementMarket(f"Unsupported settlement market: {market!r}.")


def settle_signal(signal, *, home_score, away_score):
    correct = settle_selection(
        market=signal.market,
        selection=signal.selection,
        line=signal.line,
        home_score=home_score,
        away_score=away_score,
    )
    return SettledSignal(
        market=signal.market,
        label=signal.label,
        probability=float(signal.probability),
        outcome_status="correct" if correct else "incorrect",
        selection=signal.selection,
        line=signal.line,
    )
