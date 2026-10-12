"""Causal routing features. No predictions or thresholds."""

from dataclasses import dataclass

from .unified import UnifiedProfile


@dataclass(frozen=True)
class RouterFeatures:
    match_id: int
    market: str
    model_name: str
    market_over: float
    model_over: float
    model_minus_market: float
    disagreement: float
    direction_agreement: bool
    market_confidence: float
    model_confidence: float
    bookmaker_count: int
    hours_to_kickoff: float


def extract_ou25_features(
    profile: UnifiedProfile,
    *,
    model_name="M16D",
):
    if profile.decision != "NO_PICK":
        raise ValueError("Unexpected existing decision")

    view = next(
        v for v in profile.markets
        if v.market == "OU25"
    )

    if view.consensus is None:
        return None

    models = [
        m for m in view.models
        if m.model_name == model_name
    ]

    if len(models) != 1:
        return None

    model = models[0]

    market_p = dict(
        view.consensus.probabilities
    )["OVER"]

    model_p = dict(
        model.probabilities
    )["OVER"]

    lead = (
        profile.kickoff - profile.as_of
    ).total_seconds() / 3600

    return RouterFeatures(
        match_id=profile.match_id,
        market="OU25",
        model_name=model_name,
        market_over=market_p,
        model_over=model_p,
        model_minus_market=model_p - market_p,
        disagreement=abs(model_p - market_p),
        direction_agreement=(
            (market_p >= 0.5) == (model_p >= 0.5)
        ),
        market_confidence=abs(2 * market_p - 1),
        model_confidence=abs(2 * model_p - 1),
        bookmaker_count=view.consensus.bookmaker_count,
        hours_to_kickoff=lead,
    )
