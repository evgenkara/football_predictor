"""Immutable values shared by platform adapters and their callers."""

from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Mapping

from content_engine.delivery.errors import AdapterConfigurationError
from content_engine.models import PublicationJob
from content_engine.services.publications import PublicationPackage

if TYPE_CHECKING:
    from content_engine.delivery.adapters import PlatformAdapter


def _require_governed_value(value: str, *, values, label: str) -> None:
    if value not in values:
        raise AdapterConfigurationError(f"Unsupported adapter {label}: {value!r}.")


@dataclass(frozen=True)
class AdapterCapabilities:
    """One adapter's declared subset of the existing CP-001 value universe."""

    destination: str
    supported_placements: frozenset[str]
    supported_media_kinds: frozenset[str]

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "supported_placements", frozenset(self.supported_placements)
        )
        object.__setattr__(
            self, "supported_media_kinds", frozenset(self.supported_media_kinds)
        )
        _require_governed_value(
            self.destination,
            values=PublicationJob.Destination.values,
            label="destination",
        )
        if not self.supported_placements:
            raise AdapterConfigurationError(
                "An adapter must declare at least one supported placement."
            )
        if not self.supported_media_kinds:
            raise AdapterConfigurationError(
                "An adapter must declare at least one supported media kind."
            )
        for placement in self.supported_placements:
            _require_governed_value(
                placement,
                values=PublicationJob.Placement.values,
                label="placement",
            )
        for media_kind in self.supported_media_kinds:
            _require_governed_value(
                media_kind,
                values=PublicationJob.MediaKind.values,
                label="media kind",
            )


@dataclass(frozen=True)
class AdapterDeliveryResult:
    """Immutable transport-neutral outcome returned to the invoking worker."""

    destination: str
    success: bool
    external_publication_id: str | None = None
    external_url: str | None = None
    provider_status: str = ""
    retryable: bool = False
    metadata: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _require_governed_value(
            self.destination,
            values=PublicationJob.Destination.values,
            label="result destination",
        )
        if not isinstance(self.success, bool) or not isinstance(self.retryable, bool):
            raise AdapterConfigurationError(
                "Adapter result success and retryable values must be booleans."
            )
        if self.success and self.retryable:
            raise AdapterConfigurationError(
                "A successful adapter result cannot be retryable."
            )
        if any(
            not isinstance(key, str) or not isinstance(value, str)
            for key, value in self.metadata.items()
        ):
            raise AdapterConfigurationError(
                "Adapter result metadata must contain only string keys and values."
            )
        object.__setattr__(
            self,
            "metadata",
            MappingProxyType(dict(sorted(self.metadata.items()))),
        )


@dataclass(frozen=True)
class PreparedDelivery:
    """A scheduled CP-001 package paired with its destination adapter."""

    package: PublicationPackage
    adapter: PlatformAdapter

    @property
    def destination(self) -> str:
        return self.package.destination

    @property
    def publication_job_id(self) -> int:
        return self.package.publication_job_id

    @property
    def idempotency_key(self) -> str:
        return self.package.idempotency_key
