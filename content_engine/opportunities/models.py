"""Immutable, provider-neutral domain objects for content opportunities."""

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
import math


class OpportunityContentType(str, Enum):
    MATCH_PREVIEW = "match_preview"
    PREDICTION_OF_DAY = "prediction_of_day"
    STAT_BATTLE = "stat_battle"
    POST_MATCH_REVIEW = "post_match_recap"
    WEEKEND_RADAR = "weekend_radar"


def _validate_unit_interval(value, field_name):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0.0
        or value > 1.0
    ):
        raise ValueError(f"{field_name} must be a finite number between 0 and 1.")


@dataclass(frozen=True, slots=True)
class OpportunityFeatures:
    """Explainable inputs; scored values are normalized to ``0.0 .. 1.0``."""

    time_proximity: float
    prediction_available: float
    prediction_strength: float
    prediction_market_count: int
    market_coverage: float
    competition_priority: float
    data_completeness: float

    def __post_init__(self):
        for field_name in (
            "time_proximity",
            "prediction_available",
            "prediction_strength",
            "market_coverage",
            "competition_priority",
            "data_completeness",
        ):
            _validate_unit_interval(getattr(self, field_name), field_name)
        if (
            isinstance(self.prediction_market_count, bool)
            or not isinstance(self.prediction_market_count, int)
            or self.prediction_market_count < 0
        ):
            raise ValueError("prediction_market_count must be a non-negative integer.")


@dataclass(frozen=True, slots=True)
class ScoreComponent:
    """One numeric contribution to an opportunity's weighted score."""

    feature: str
    feature_value: float
    weight: float
    contribution: float

    def __post_init__(self):
        if not self.feature:
            raise ValueError("Score component feature is required.")
        _validate_unit_interval(self.feature_value, "feature_value")
        _validate_unit_interval(self.weight, "weight")
        _validate_unit_interval(self.contribution, "contribution")


@dataclass(frozen=True, slots=True)
class ContentOpportunity:
    """An ephemeral statement that Magicscore could create match content."""

    match_id: int
    content_type: OpportunityContentType
    kickoff_at: datetime
    score: float
    rank: int | None
    features: OpportunityFeatures
    score_components: tuple[ScoreComponent, ...]
    reasons: tuple[str, ...]
    prediction_snapshot_id: int | None
    eligible: bool = True

    def __post_init__(self):
        if isinstance(self.match_id, bool) or not isinstance(self.match_id, int) or self.match_id <= 0:
            raise ValueError("match_id must be a positive canonical Match ID.")
        if not isinstance(self.content_type, OpportunityContentType):
            raise TypeError("content_type must be an OpportunityContentType.")
        if self.kickoff_at.tzinfo is None or self.kickoff_at.utcoffset() is None:
            raise ValueError("kickoff_at must be timezone-aware.")
        _validate_unit_interval(self.score, "score")
        if self.rank is not None and (
            isinstance(self.rank, bool) or not isinstance(self.rank, int) or self.rank <= 0
        ):
            raise ValueError("rank must be a positive integer or None.")
        if self.prediction_snapshot_id is not None and (
            isinstance(self.prediction_snapshot_id, bool)
            or not isinstance(self.prediction_snapshot_id, int)
            or self.prediction_snapshot_id <= 0
        ):
            raise ValueError("prediction_snapshot_id must be a positive ID or None.")


def build_content_key_preview(opportunity):
    """Return a deterministic future ``ContentItem.content_key`` without writing it."""

    if not isinstance(opportunity, ContentOpportunity):
        raise TypeError("opportunity must be a ContentOpportunity.")
    if opportunity.content_type == OpportunityContentType.MATCH_PREVIEW:
        kickoff_day = opportunity.kickoff_at.astimezone(timezone.utc).strftime("%Y%m%d")
        return f"match-preview:{opportunity.match_id}:{kickoff_day}"
    if opportunity.content_type == OpportunityContentType.STAT_BATTLE:
        return f"stat-battle:{opportunity.match_id}:last5:v1"
    if opportunity.prediction_snapshot_id is None:
        raise ValueError("Prediction-backed content keys require snapshot provenance.")
    prefix = (
        "post-match-review"
        if opportunity.content_type == OpportunityContentType.POST_MATCH_REVIEW
        else "prediction-of-day"
    )
    return f"{prefix}:{opportunity.match_id}:{opportunity.prediction_snapshot_id}"
