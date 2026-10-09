from __future__ import annotations

import json
import os
from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from provider_data.adapters.base import AdapterResponse, EndpointDefinition, ProviderAdapter
from provider_data.adapters.registry import registry
from provider_data.models import ProviderCapabilityCode


BASE_URL = "https://sports.bzzoiro.com/api/v2"


@dataclass(frozen=True)
class BSDResponse:
    status: int | None
    payload: object | None
    headers: dict
    raw: bytes
    error: str = ""


class BSDClient:
    def __init__(
        self,
        *,
        api_key=None,
        timeout=30,
    ):
        self.api_key = (
            api_key
            or os.environ.get(
                "BSD_API_KEY"
            )
        )

        if not self.api_key:
            raise RuntimeError(
                "BSD_API_KEY is missing"
            )

        self.timeout = timeout

    def get(
        self,
        path,
        *,
        params=None,
    ):
        if not path.startswith("/"):
            path = "/" + path

        url = BASE_URL + path

        if params:
            query = urlencode(
                {
                    k: v
                    for k, v
                    in params.items()
                    if v is not None
                }
            )

            if query:
                url += "?" + query

        request = Request(
            url,
            headers={
                "Authorization": (
                    f"Token {self.api_key}"
                ),
                "Accept": (
                    "application/json"
                ),
                "User-Agent": (
                    "Magicscore-"
                    "ProviderData/1.0"
                ),
            },
            method="GET",
        )

        try:
            with urlopen(
                request,
                timeout=self.timeout,
            ) as response:
                raw = response.read()

                payload = self._decode(
                    raw
                )

                return BSDResponse(
                    status=response.status,
                    payload=payload,
                    headers=self._headers(
                        response.headers
                    ),
                    raw=raw,
                )

        except HTTPError as exc:
            raw = exc.read()

            return BSDResponse(
                status=exc.code,
                payload=self._decode(
                    raw
                ),
                headers=self._headers(
                    exc.headers
                ),
                raw=raw,
                error=raw.decode(
                    "utf-8",
                    errors="replace",
                )[:2000],
            )

        except URLError as exc:
            return BSDResponse(
                status=None,
                payload=None,
                headers={},
                raw=b"",
                error=str(exc),
            )

    @staticmethod
    def _decode(raw):
        if not raw:
            return None

        try:
            return json.loads(
                raw.decode("utf-8")
            )
        except Exception:
            return None

    @staticmethod
    def _headers(headers):
        if not headers:
            return {}

        allowed = {
            "content-type",
            "etag",
            "last-modified",
            "retry-after",
            "ratelimit",
            "ratelimit-policy",
            "x-ratelimit-limit",
            "x-ratelimit-remaining",
            "x-ratelimit-reset",
        }

        return {
            str(k): str(v)
            for k, v in headers.items()
            if str(k).lower()
            in allowed
        }


@registry.register
class BSDFootballAdapter(ProviderAdapter):
    slug = "bsd_football"
    endpoints = (
        EndpointDefinition("fixtures", ProviderCapabilityCode.FIXTURES, "/events/"),
        EndpointDefinition("scores", ProviderCapabilityCode.RESULTS, "/events/{match_id}/"),
        EndpointDefinition("statistics", ProviderCapabilityCode.TEAM_MATCH_STATS, "/events/{match_id}/stats/"),
        EndpointDefinition("lineups", ProviderCapabilityCode.LINEUPS, "/events/{match_id}/lineups/"),
        EndpointDefinition("players", ProviderCapabilityCode.PLAYER_MATCH_STATS, "/events/{match_id}/player-stats/"),
        EndpointDefinition("events", ProviderCapabilityCode.EVENTS, "/events/{match_id}/incidents/"),
        EndpointDefinition("standings", ProviderCapabilityCode.STANDINGS, "/leagues/{league_id}/"),
    )
    normalizer_versions = {}

    def __init__(self, client=None):
        self.client = client or BSDClient()

    def execute(self, request):
        response = self.client.get(request.path, params=dict(request.params))
        return AdapterResponse(
            response.status, response.payload, response.raw, response.headers,
            self.semantic_status(response.status, response.payload), response.error,
        )
