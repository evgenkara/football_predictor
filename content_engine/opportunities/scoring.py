"""Explicit explainable scoring profiles for content opportunities."""

from dataclasses import dataclass
import math

from content_engine.opportunities.models import (
    OpportunityContentType,
    OpportunityFeatures,
    ScoreComponent,
)


@dataclass(frozen=True, slots=True)
class WeightProfile:
    time_proximity: float
    prediction_available: float
    prediction_strength: float
    market_coverage: float
    competition_priority: float
    data_completeness: float

    def __post_init__(self):
        weights = self.as_dict()
        for name, value in weights.items():
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or value < 0.0
                or value > 1.0
            ):
                raise ValueError(f"Weight {name} must be a finite value in 0..1.")
        if not math.isclose(math.fsum(weights.values()), 1.0, abs_tol=1e-12):
            raise ValueError("Opportunity score weights must sum to 1.0.")

    def as_dict(self):
        return {
            "time_proximity": self.time_proximity,
            "prediction_available": self.prediction_available,
            "prediction_strength": self.prediction_strength,
            "market_coverage": self.market_coverage,
            "competition_priority": self.competition_priority,
            "data_completeness": self.data_completeness,
        }


MATCH_PREVIEW_WEIGHTS = WeightProfile(
    time_proximity=0.35,
    prediction_available=0.10,
    prediction_strength=0.05,
    market_coverage=0.05,
    competition_priority=0.20,
    data_completeness=0.25,
)

PREDICTION_OF_DAY_WEIGHTS = WeightProfile(
    time_proximity=0.20,
    prediction_available=0.00,
    prediction_strength=0.35,
    market_coverage=0.25,
    competition_priority=0.15,
    data_completeness=0.05,
)

STAT_BATTLE_WEIGHTS = WeightProfile(
    time_proximity=0.45,
    prediction_available=0.00,
    prediction_strength=0.00,
    market_coverage=0.00,
    competition_priority=0.25,
    data_completeness=0.30,
)

POST_MATCH_REVIEW_WEIGHTS = WeightProfile(
    time_proximity=0.45,
    prediction_available=0.00,
    prediction_strength=0.20,
    market_coverage=0.20,
    competition_priority=0.10,
    data_completeness=0.05,
)

# Weekend Radar owns collection-level ranking in opportunities.weekend_radar.
# This profile exists only to keep the generic single-match selector exhaustive;
# callers should use select_weekend_radar() for the canonical format.
WEEKEND_RADAR_WEIGHTS = MATCH_PREVIEW_WEIGHTS

WEIGHT_PROFILES = {
    OpportunityContentType.MATCH_PREVIEW: MATCH_PREVIEW_WEIGHTS,
    OpportunityContentType.PREDICTION_OF_DAY: PREDICTION_OF_DAY_WEIGHTS,
    OpportunityContentType.STAT_BATTLE: STAT_BATTLE_WEIGHTS,
    OpportunityContentType.POST_MATCH_REVIEW: POST_MATCH_REVIEW_WEIGHTS,
    OpportunityContentType.WEEKEND_RADAR: WEEKEND_RADAR_WEIGHTS,
}


def score_features(content_type, features):
    """Return the weighted score and its complete numeric breakdown."""

    if not isinstance(content_type, OpportunityContentType):
        raise TypeError("content_type must be an OpportunityContentType.")
    if not isinstance(features, OpportunityFeatures):
        raise TypeError("features must be OpportunityFeatures.")
    profile = WEIGHT_PROFILES[content_type]
    feature_values = {
        "time_proximity": features.time_proximity,
        "prediction_available": features.prediction_available,
        "prediction_strength": features.prediction_strength,
        "market_coverage": features.market_coverage,
        "competition_priority": features.competition_priority,
        "data_completeness": features.data_completeness,
    }
    components = tuple(
        ScoreComponent(
            feature=name,
            feature_value=feature_values[name],
            weight=weight,
            contribution=feature_values[name] * weight,
        )
        for name, weight in profile.as_dict().items()
    )
    score = math.fsum(component.contribution for component in components)
    if score < -1e-12 or score > 1.0 + 1e-12:
        raise ValueError("Weighted opportunity score fell outside 0..1.")
    score = min(1.0, max(0.0, score))
    return score, components
