"""Immutable values produced by deterministic content generation."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import math
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from content_engine.models import ContentItem


class GeneratedSectionKind(str, Enum):
    HOOK = "hook"
    CONTEXT = "context"
    PRIMARY_SIGNAL = "primary_signal"
    SUPPORTING_SIGNALS = "supporting_signals"
    STAT_COMPARISON = "stat_comparison"
    FINAL_SCORE = "final_score"
    REVIEW_SIGNAL = "review_signal"
    CTA = "cta"


@dataclass(frozen=True, slots=True)
class GeneratedFact:
    name: str
    value: str


@dataclass(frozen=True, slots=True)
class GeneratedSection:
    kind: GeneratedSectionKind
    text: str
    facts: tuple[GeneratedFact, ...] = ()


@dataclass(frozen=True, slots=True)
class GeneratedPredictionSignal:
    """One display-ready selection from one persisted probability group."""

    market: str
    label: str
    probability: int | float
    separation: float
    team: str | None = None
    selection: str | None = None
    line: str | None = None

    def __post_init__(self):
        for field_name, value in (
            ("probability", self.probability),
            ("separation", self.separation),
        ):
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or value < 0
                or value > 1
            ):
                raise ValueError(f"{field_name} must be a finite number in 0..1.")


@dataclass(frozen=True, slots=True)
class GeneratedCTA:
    text: str


@dataclass(frozen=True, slots=True)
class GeneratedContent:
    content_type: str
    match_id: int
    home_team: str
    away_team: str
    tournament: str
    country_code: str
    kickoff_at: str
    prediction_snapshot_id: int | None
    title: str
    hook: str
    sections: tuple[GeneratedSection, ...]
    signals: tuple[GeneratedPredictionSignal, ...]
    cta: GeneratedCTA
    script_text: str
    payload_version: str
    generator_name: str
    generator_version: str
    format_payload: dict | None = None


class GenerationDisposition(str, Enum):
    CREATED = "created"
    EXISTING = "existing"


@dataclass(frozen=True, slots=True)
class ContentGenerationResult:
    disposition: GenerationDisposition
    content_item: ContentItem


class ContentGenerationError(Exception):
    """Base class for controlled FC-003 business failures."""


class InvalidGenerationInput(ContentGenerationError):
    pass


class UnsupportedContentType(ContentGenerationError):
    pass


class StaleOpportunity(ContentGenerationError):
    pass


class UnavailablePrediction(ContentGenerationError):
    pass


class InvalidOpportunityProvenance(ContentGenerationError):
    pass


class ContentProvenanceConflict(ContentGenerationError):
    pass


class GeneratedContentValidationError(ContentGenerationError):
    pass
