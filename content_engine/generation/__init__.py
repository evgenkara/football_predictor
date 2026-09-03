"""Public FC-003 deterministic structured-content generation boundary."""

from content_engine.generation.generator import generate_content_from_opportunity
from content_engine.generation.weekend_radar import (
    build_weekend_radar_content_key,
    generate_weekend_radar_content,
)
from content_engine.generation.models import (
    ContentGenerationError,
    ContentGenerationResult,
    ContentProvenanceConflict,
    GeneratedContent,
    GeneratedCTA,
    GeneratedFact,
    GeneratedPredictionSignal,
    GeneratedSection,
    GenerationDisposition,
    InvalidGenerationInput,
    InvalidOpportunityProvenance,
    StaleOpportunity,
    UnavailablePrediction,
    UnsupportedContentType,
)

__all__ = [
    "ContentGenerationError",
    "ContentGenerationResult",
    "ContentProvenanceConflict",
    "GeneratedContent",
    "GeneratedCTA",
    "GeneratedFact",
    "GeneratedPredictionSignal",
    "GeneratedSection",
    "GenerationDisposition",
    "InvalidGenerationInput",
    "InvalidOpportunityProvenance",
    "StaleOpportunity",
    "UnavailablePrediction",
    "UnsupportedContentType",
    "generate_content_from_opportunity",
    "build_weekend_radar_content_key",
    "generate_weekend_radar_content",
]
