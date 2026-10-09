from __future__ import annotations

import json

from data_collector.api_football.client import ApiFootballClient
from provider_data.adapters.base import AdapterResponse, EndpointDefinition, ProviderAdapter
from provider_data.adapters.registry import registry
from provider_data.models import ProviderCapabilityCode


DEFAULT_RETRY = {"max_attempts": 4, "backoff_seconds": [1, 2, 5], "retry_429": True}


@registry.register
class ApiFootballAdapter(ProviderAdapter):
    slug = "api_football"
    endpoints = (
        EndpointDefinition("fixtures", ProviderCapabilityCode.FIXTURES, "/fixtures", retry_policy=DEFAULT_RETRY),
        EndpointDefinition("scores", ProviderCapabilityCode.RESULTS, "/fixtures", retry_policy=DEFAULT_RETRY),
        EndpointDefinition("statistics", ProviderCapabilityCode.TEAM_MATCH_STATS, "/fixtures/statistics", retry_policy=DEFAULT_RETRY, metadata={"match_identity_param": "fixture"}),
        EndpointDefinition("lineups", ProviderCapabilityCode.LINEUPS, "/fixtures/lineups", retry_policy=DEFAULT_RETRY, metadata={"match_identity_param": "fixture"}),
        EndpointDefinition("players", ProviderCapabilityCode.PLAYER_MATCH_STATS, "/fixtures/players", retry_policy=DEFAULT_RETRY),
        EndpointDefinition("events", ProviderCapabilityCode.EVENTS, "/fixtures/events", retry_policy=DEFAULT_RETRY, metadata={"match_identity_param": "fixture"}),
        EndpointDefinition("standings", ProviderCapabilityCode.STANDINGS, "/standings", retry_policy=DEFAULT_RETRY),
        EndpointDefinition("odds", ProviderCapabilityCode.ODDS, "/odds", retry_policy=DEFAULT_RETRY),
    )
    normalizer_versions = {
        ProviderCapabilityCode.TEAM_MATCH_STATS: "api_football_stats_v1",
        ProviderCapabilityCode.LINEUPS: "api_football_lineups_v1",
        ProviderCapabilityCode.EVENTS: "api_football_events_v1",
    }

    def __init__(self, client=None):
        self.client = client or ApiFootballClient()

    def execute(self, request):
        payload = self.client.get(request.path.lstrip("/"), dict(request.params), use_cache=False)
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        return AdapterResponse(200, payload, raw, {}, self.semantic_status(200, payload))
