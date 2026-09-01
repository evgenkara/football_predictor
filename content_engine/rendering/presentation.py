"""Deterministic human presentation policy, separate from canonical facts."""

from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class PresentationError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class RenderPresentationContext:
    timezone: str = "UTC"

    def zoneinfo(self):
        if not isinstance(self.timezone, str) or not self.timezone.strip():
            raise PresentationError("Display timezone must be a valid IANA timezone.")
        try:
            return ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise PresentationError("Display timezone must be a valid IANA timezone.") from exc


def parse_canonical_kickoff(value):
    if not isinstance(value, str) or not value.strip():
        raise PresentationError("Canonical kickoff must be non-empty text.")
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    try:
        kickoff = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise PresentationError("Canonical kickoff must be valid ISO-8601.") from exc
    if kickoff.tzinfo is None or kickoff.utcoffset() is None:
        raise PresentationError("Canonical kickoff must be timezone-aware.")
    return kickoff


def format_kickoff(value, context=None):
    presentation = context or RenderPresentationContext()
    zone = presentation.zoneinfo()
    kickoff = parse_canonical_kickoff(value).astimezone(zone)
    zone_label = "UTC" if presentation.timezone == "UTC" else presentation.timezone.rsplit("/", 1)[-1].replace("_", " ")
    return f"{kickoff.day} {kickoff:%b} • {kickoff:%H:%M} {zone_label}"
