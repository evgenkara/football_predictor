from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Mapping

from provider_data.models import ProviderCapabilityCode, SemanticStatus


@dataclass(frozen=True)
class EndpointDefinition:
    key: str
    capability: str
    path_template: str
    quota_cost: int = 1
    retry_policy: Mapping[str, Any] = field(default_factory=dict)
    metadata: Mapping[str, Any] = field(default_factory=dict)
    operational: bool = True


@dataclass(frozen=True)
class PreparedRequest:
    endpoint_key: str
    path: str
    params: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AdapterResponse:
    status_code: int | None
    payload: Any
    raw_body: bytes
    headers: Mapping[str, str]
    semantic_status: str
    error: str = ""


class ProviderAdapter(ABC):
    slug: str
    endpoints: tuple[EndpointDefinition, ...]
    normalizer_versions: Mapping[str, str] = {}

    @property
    def capabilities(self) -> frozenset[str]:
        return frozenset(
            endpoint.capability for endpoint in self.endpoints if endpoint.operational
        )

    def endpoint(self, key: str) -> EndpointDefinition:
        for endpoint in self.endpoints:
            if endpoint.key == key:
                if not endpoint.operational:
                    raise NotImplementedError(
                        f"{self.slug}:{key} is declared but not operational"
                    )
                return endpoint
        raise KeyError(f"Unknown {self.slug} endpoint: {key}")

    def prepare(
        self,
        endpoint_key: str,
        *,
        path_values: Mapping[str, Any] | None = None,
        params: Mapping[str, Any] | None = None,
    ) -> PreparedRequest:
        endpoint = self.endpoint(endpoint_key)
        path = endpoint.path_template.format(**(path_values or {}))
        return PreparedRequest(endpoint_key, path, dict(params or {}))

    @abstractmethod
    def execute(self, request: PreparedRequest) -> AdapterResponse:
        """Perform one already-reserved transport attempt."""

    @staticmethod
    def semantic_status(status_code, payload) -> str:
        if status_code == 429:
            return SemanticStatus.RATE_LIMITED
        if status_code in {401, 403}:
            return SemanticStatus.FORBIDDEN
        if status_code is None or status_code >= 400:
            return SemanticStatus.ERROR
        if payload in (None, [], {}):
            return SemanticStatus.EMPTY
        return SemanticStatus.SUCCESS

    def normalize(self, capability: str, snapshot):
        raise NotImplementedError(
            f"{self.slug} has no {capability} normalizer registered"
        )
