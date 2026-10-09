from __future__ import annotations

from provider_data.models import ProviderCapabilityCode
from provider_data.normalizers import api_football, bsd_football, highlightly
from provider_data.normalizers.base import NormalizationOutput
from provider_data.normalizers.goal_api import normalize_lineup_payload, normalize_statistics_payload


def _goal_stats(payload):
    result = normalize_statistics_payload(payload)
    return NormalizationOutput(
        stats=result["stats"],
        conflicts=result["conflicts"],
        source_types=result["source_types"],
    )


def _goal_lineup(payload):
    return NormalizationOutput(lineup=normalize_lineup_payload(payload))


NORMALIZERS = {
    ("api_football", ProviderCapabilityCode.TEAM_MATCH_STATS): (api_football.VERSION, api_football.normalize_statistics),
    ("api_football", ProviderCapabilityCode.LINEUPS): (api_football.VERSION, api_football.normalize_lineups),
    ("api_football", ProviderCapabilityCode.EVENTS): (api_football.VERSION, api_football.normalize_events),
    ("bsd_football", ProviderCapabilityCode.TEAM_MATCH_STATS): (bsd_football.VERSION, bsd_football.normalize_statistics),
    ("bsd_football", ProviderCapabilityCode.LINEUPS): (bsd_football.VERSION, bsd_football.normalize_lineups),
    ("bsd_football", ProviderCapabilityCode.EVENTS): (bsd_football.VERSION, bsd_football.normalize_events),
    ("goal_api", ProviderCapabilityCode.TEAM_MATCH_STATS): ("goal_stats_v3", _goal_stats),
    ("goal_api", ProviderCapabilityCode.LINEUPS): ("goal_lineup_v1", _goal_lineup),
    ("highlightly", ProviderCapabilityCode.TEAM_MATCH_STATS): (highlightly.VERSION, highlightly.normalize_statistics),
    ("highlightly", ProviderCapabilityCode.LINEUPS): (highlightly.VERSION, highlightly.normalize_lineups),
    ("highlightly", ProviderCapabilityCode.EVENTS): (highlightly.VERSION, highlightly.normalize_events),
}


def get_normalizer(provider_slug, capability):
    try:
        return NORMALIZERS[(provider_slug, capability)]
    except KeyError as exc:
        raise KeyError(f"No normalizer for {provider_slug}:{capability}") from exc
