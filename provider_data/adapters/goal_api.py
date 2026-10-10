from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from provider_data.adapters.base import AdapterResponse, EndpointDefinition, ProviderAdapter
from provider_data.adapters.registry import registry
from provider_data.models import ProviderCapabilityCode


DEFAULT_BASE_URL = "https://api.goal-api.com/v1"


class GoalApiError(RuntimeError):
    pass


class GoalApiConfigurationError(GoalApiError):
    pass


class GoalApiNetworkError(GoalApiError):
    pass


@dataclass(frozen=True)
class GoalApiResponse:
    status_code: int
    payload: Any
    raw_body: bytes
    headers: dict[str, str]
    path: str
    params: dict[str, Any]

    @property
    def success(self) -> bool:
        return (
            200 <= self.status_code < 300
            and isinstance(self.payload, dict)
            and self.payload.get("success") is True
        )


def _safe_headers(headers) -> dict[str, str]:
    """
    Keep only non-secret response metadata useful for provenance /
    rate-limit diagnostics.
    """
    allowed = {
        "content-type",
        "content-length",
        "date",
        "retry-after",
        "x-ratelimit-limit",
        "x-ratelimit-remaining",
        "x-ratelimit-reset",
        "ratelimit-limit",
        "ratelimit-remaining",
        "ratelimit-reset",
    }

    result = {}

    if headers is None:
        return result

    for key, value in headers.items():
        k = str(key).lower()

        if k in allowed:
            result[k] = str(value)

    return result


class GoalApiClient:
    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = 30.0,
    ):
        self.api_key = (
            api_key
            or os.environ.get("GOAL_API_KEY", "")
        ).strip()

        if not self.api_key:
            raise GoalApiConfigurationError(
                "GOAL_API_KEY is not set."
            )

        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def get(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        quota_reservation_id: int | None = None,
    ) -> GoalApiResponse:
        if not quota_reservation_id:
            raise GoalApiConfigurationError(
                "Direct GOAL transport is disabled; reserve shared quota first."
            )
        params = {
            str(k): v
            for k, v in (params or {}).items()
            if v is not None
        }

        normalized_path = "/" + path.lstrip("/")
        url = self.base_url + normalized_path

        if params:
            url += "?" + urlencode(params, doseq=True)

        request = Request(
            url,
            method="GET",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Accept": "application/json",
                "User-Agent": "Magicscore-GOAL-API/1.0",
            },
        )

        try:
            with urlopen(request, timeout=self.timeout) as response:
                status_code = int(response.status)
                raw_body = response.read()
                response_headers = _safe_headers(
                    response.headers
                )

        except HTTPError as exc:
            status_code = int(exc.code)
            raw_body = exc.read()
            response_headers = _safe_headers(
                exc.headers
            )

        except URLError as exc:
            raise GoalApiNetworkError(
                f"GOAL API network error: {exc.reason}"
            ) from exc

        except TimeoutError as exc:
            raise GoalApiNetworkError(
                "GOAL API request timed out."
            ) from exc

        payload = None

        if raw_body:
            try:
                payload = json.loads(
                    raw_body.decode("utf-8")
                )
            except (UnicodeDecodeError, json.JSONDecodeError):
                payload = None

        return GoalApiResponse(
            status_code=status_code,
            payload=payload,
            raw_body=raw_body,
            headers=response_headers,
            path=normalized_path,
            params=params,
        )


@registry.register
class GoalApiAdapter(ProviderAdapter):
    slug = "goal_api"
    endpoints = (
        EndpointDefinition("fixtures", ProviderCapabilityCode.FIXTURES, "/fixtures/date/{date}"),
        EndpointDefinition("scores", ProviderCapabilityCode.RESULTS, "/fixtures/{match_id}"),
        EndpointDefinition("statistics", ProviderCapabilityCode.TEAM_MATCH_STATS, "/fixtures/{match_id}/statistics"),
        EndpointDefinition("lineups", ProviderCapabilityCode.LINEUPS, "/fixtures/{match_id}/lineups"),
        EndpointDefinition("players", ProviderCapabilityCode.PLAYER_MATCH_STATS, "/fixtures/{match_id}/players"),
        EndpointDefinition("events", ProviderCapabilityCode.EVENTS, "/fixtures/{match_id}/events"),
        EndpointDefinition("standings", ProviderCapabilityCode.STANDINGS, "/standings"),
        EndpointDefinition("odds", ProviderCapabilityCode.ODDS, "/odds"),
    )
    normalizer_versions = {
        ProviderCapabilityCode.TEAM_MATCH_STATS: "goal_stats_v3",
        ProviderCapabilityCode.LINEUPS: "goal_lineup_v1",
    }

    def __init__(self, client=None):
        self.client = client or GoalApiClient()
        self.quota_reservation_id = None

    def authorize_quota(self, reservation):
        if reservation.provider.slug != self.slug:
            raise GoalApiConfigurationError("GOAL quota reservation provider mismatch.")
        self.quota_reservation_id = reservation.pk

    def execute(self, request):
        if isinstance(self.client, GoalApiClient):
            # ProviderTaskExecutor reserves through QuotaManager before execute.
            response = self.client.get(
                request.path,
                dict(request.params),
                quota_reservation_id=self.quota_reservation_id,
            )
        else:
            response = self.client.get(request.path, dict(request.params))
        return AdapterResponse(
            response.status_code, response.payload, response.raw_body, response.headers,
            self.semantic_status(response.status_code, response.payload),
        )
