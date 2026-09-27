"""Read-only BETON/Altenar research adapter."""

from .client import BetonAccessStopped, BetonAltenarClient, BetonClientError
from .matcher import BetonFixtureMatcher, FixtureCandidate, MatchClassification
from .parser import BetonAltenarParser, deduplicate_events
from .provider import BetonAltenarOddsProvider

__all__ = [
    "BetonAccessStopped",
    "BetonAltenarClient",
    "BetonAltenarOddsProvider",
    "BetonAltenarParser",
    "BetonClientError",
    "BetonFixtureMatcher",
    "FixtureCandidate",
    "MatchClassification",
    "deduplicate_events",
]
