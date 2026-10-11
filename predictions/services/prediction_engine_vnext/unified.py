"""Unified Probability Engine: causal, frozen evidence only."""

from dataclasses import dataclass
from datetime import datetime
from math import isfinite

from .market import MARKETS, Consensus


def aware(value):
    if (
        not isinstance(value, datetime)
        or value.tzinfo is None
        or value.utcoffset() is None
    ):
        raise ValueError("Timezone-aware datetime required")
    return value


def validate_vector(market, probabilities):
    if market not in MARKETS:
        raise ValueError("Unknown market")

    expected = MARKETS[market][1]
    values = dict(probabilities)

    if (
        len(values) != len(probabilities)
        or set(values) != set(expected)
    ):
        raise ValueError("Incomplete or duplicated outcomes")

    result = []

    for side in expected:
        p = values[side]

        if (
            isinstance(p, bool)
            or not isinstance(p, (int, float))
            or not isfinite(p)
            or not 0 <= p <= 1
        ):
            raise ValueError("Invalid probability")

        result.append((side, float(p)))

    if abs(sum(p for _, p in result) - 1.0) > 1e-6:
        raise ValueError("Probabilities do not sum to one")

    return tuple(result)


@dataclass(frozen=True)
class ModelEvidence:
    match_id: int
    kickoff: datetime
    market: str
    model_name: str
    freeze_sha256: str
    source_snapshot_id: str
    input_available_at: datetime
    scored_at: datetime
    published_at: datetime
    probabilities: tuple[tuple[str, float], ...]


@dataclass(frozen=True)
class MarketView:
    market: str
    status: str
    consensus: Consensus | None
    models: tuple[ModelEvidence, ...]


@dataclass(frozen=True)
class UnifiedProfile:
    match_id: int
    kickoff: datetime
    as_of: datetime
    markets: tuple[MarketView, ...]
    decision: str = "NO_PICK"


def build_profile(
    *,
    match_id,
    kickoff,
    as_of,
    market_consensus,
    market_snapshot_id=None,
    market_captured_at=None,
    model_evidence=(),
):
    kickoff = aware(kickoff)
    as_of = aware(as_of)

    if not isinstance(match_id, int) or match_id <= 0:
        raise ValueError("Invalid match ID")

    if as_of >= kickoff:
        raise ValueError("Decision must precede kickoff")

    if market_consensus:
        captured = aware(market_captured_at)

        if (
            not market_snapshot_id
            or captured > as_of
            or captured >= kickoff
        ):
            raise ValueError("Invalid market snapshot timing")

    for market, item in market_consensus.items():
        if (
            market not in MARKETS
            or not isinstance(item, Consensus)
            or item.match_id != match_id
            or item.market != market
            or item.bookmaker_count < 2
        ):
            raise ValueError("Invalid market consensus")

        validate_vector(market, item.probabilities)

    grouped = {name: [] for name in MARKETS}
    seen = set()

    for model in model_evidence:
        if model.match_id != match_id:
            raise ValueError("Model match identity mismatch")

        if aware(model.kickoff) != kickoff:
            raise ValueError("Model kickoff mismatch")

        if (
            not model.model_name
            or not model.source_snapshot_id
            or len(model.freeze_sha256) != 64
            or any(
                c not in "0123456789abcdef"
                for c in model.freeze_sha256.lower()
            )
        ):
            raise ValueError("Invalid model provenance")

        if not (
            aware(model.input_available_at)
            <= aware(model.scored_at)
            <= aware(model.published_at)
            <= as_of
            < kickoff
        ):
            raise ValueError("Non-causal model evidence")

        validate_vector(model.market, model.probabilities)

        identity = (model.model_name, model.market)

        if identity in seen:
            raise ValueError("Duplicate model/market evidence")

        seen.add(identity)
        grouped[model.market].append(model)

    views = []

    for market in MARKETS:
        baseline = market_consensus.get(market)
        models = tuple(grouped[market])

        if baseline and models:
            status = "MARKET_AND_MODEL"
        elif baseline:
            status = "MARKET_ONLY"
        elif models:
            status = "MODEL_ONLY"
        else:
            status = "NO_DATA"

        views.append(
            MarketView(
                market=market,
                status=status,
                consensus=baseline,
                models=models,
            )
        )

    return UnifiedProfile(
        match_id=match_id,
        kickoff=kickoff,
        as_of=as_of,
        markets=tuple(views),
    )
