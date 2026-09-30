"""Read-only BETON/Altenar research adapter."""

from .client import BetonAccessStopped, BetonAltenarClient, BetonClientError
from .matcher import BetonFixtureMatcher, FixtureCandidate, MatchClassification
from .parser import BetonAltenarParser, deduplicate_events
from .provider import BetonAltenarOddsProvider
from .safe_resolution import (
    SafeFixtureResolution,
    SafeFixtureResolutionRun,
    resolve_safe_fixtures,
)

__all__ = [
    "BetonAccessStopped",
    "BetonAltenarClient",
    "BetonAltenarOddsProvider",
    "BetonAltenarParser",
    "BetonClientError",
    "BetonFixtureMatcher",
    "FixtureCandidate",
    "MatchClassification",
    "SafeFixtureResolution",
    "SafeFixtureResolutionRun",
    "deduplicate_events",
    "resolve_safe_fixtures",
]
