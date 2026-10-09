from __future__ import annotations

from provider_data.normalizers.api_football import (
    normalize_events as api_events,
    normalize_lineups as api_lineups,
    normalize_statistics as api_statistics,
)
from provider_data.normalizers.base import NormalizationOutput
from provider_data.normalizers.bsd_football import (
    normalize_events as bsd_events,
    normalize_lineups as bsd_lineups,
    normalize_statistics as bsd_statistics,
)


VERSION = "highlightly_canonical_v1"


def _wrapped(payload):
    if isinstance(payload, dict) and isinstance(payload.get("data"), list):
        return {"response": payload["data"]}
    return payload or {}


def normalize_statistics(payload):
    wrapped = _wrapped(payload)
    result = api_statistics(wrapped)
    return result if result.stats else bsd_statistics(payload)


def normalize_lineups(payload):
    wrapped = _wrapped(payload)
    result = api_lineups(wrapped)
    return result if result.lineup.get("players") else bsd_lineups(payload)


def normalize_events(payload):
    wrapped = _wrapped(payload)
    result = api_events(wrapped)
    return result if result.events else bsd_events(payload)
