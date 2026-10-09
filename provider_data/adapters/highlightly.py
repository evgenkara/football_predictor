from __future__ import annotations

import json
import os

import requests

from provider_data.adapters.base import AdapterResponse, EndpointDefinition, ProviderAdapter
from provider_data.adapters.registry import registry
from provider_data.models import ProviderCapabilityCode


SAFE_HEADERS = {
    "content-type", "date", "retry-after", "x-ratelimit-limit",
    "x-ratelimit-remaining", "x-ratelimit-reset",
}


@registry.register
class HighlightlyAdapter(ProviderAdapter):
    slug = "highlightly"
    endpoints = (
        EndpointDefinition("fixtures", ProviderCapabilityCode.FIXTURES, "/matches"),
        EndpointDefinition("match_detail", ProviderCapabilityCode.EVENTS, "/matches/{match_id}"),
        EndpointDefinition("statistics", ProviderCapabilityCode.TEAM_MATCH_STATS, "/statistics/{match_id}"),
        EndpointDefinition("lineups", ProviderCapabilityCode.LINEUPS, "/lineups/{match_id}"),
        EndpointDefinition("players", ProviderCapabilityCode.PLAYER_MATCH_STATS, "/box-score/{match_id}"),
        EndpointDefinition("standings", ProviderCapabilityCode.STANDINGS, "/standings"),
        EndpointDefinition("odds", ProviderCapabilityCode.ODDS, "/odds"),
    )
    normalizer_versions = {}

    def __init__(self, *, api_key=None, base_url="https://soccer.highlightly.net", session=None, timeout=30):
        self.api_key = (api_key or os.environ.get("HIGHLIGHTLY_API_KEY", "")).strip()
        if not self.api_key:
            raise RuntimeError("HIGHLIGHTLY_API_KEY is missing")
        self.base_url = base_url.rstrip("/")
        self.session = session or requests.Session()
        self.timeout = timeout

    def execute(self, request):
        response = self.session.get(
            self.base_url + request.path,
            params=dict(request.params),
            headers={"x-api-key": self.api_key, "Accept": "application/json"},
            timeout=self.timeout,
        )
        raw = response.content
        try:
            payload = response.json()
        except (ValueError, json.JSONDecodeError):
            payload = None
        headers = {
            str(k).lower(): str(v) for k, v in response.headers.items()
            if str(k).lower() in SAFE_HEADERS
        }
        return AdapterResponse(
            response.status_code, payload, raw, headers,
            self.semantic_status(response.status_code, payload),
            "" if response.ok else response.text[:1000],
        )
