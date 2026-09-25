"""Platform adapter protocol and deterministic offline recording implementation."""

from __future__ import annotations

import hashlib
from typing import Iterable, Protocol, runtime_checkable

from content_engine.delivery.errors import AdapterCapabilityError
from content_engine.delivery.models import AdapterCapabilities, AdapterDeliveryResult
from content_engine.services.publications import PublicationPackage


@runtime_checkable
class PlatformAdapter(Protocol):
    """Transport-neutral contract implemented by one destination adapter."""

    destination: str

    def capabilities(self) -> AdapterCapabilities:
        """Declare the governed placements and media kinds this adapter supports."""

    def publish(self, package: PublicationPackage) -> AdapterDeliveryResult:
        """Deliver one immutable package without mutating its PublicationJob."""


def validate_adapter_package(
    capabilities: AdapterCapabilities, package: PublicationPackage
) -> None:
    """Fail before transport when a package is outside adapter capabilities."""

    if not isinstance(package, PublicationPackage):
        raise AdapterCapabilityError(
            "Adapters accept only the authoritative CP-001 PublicationPackage."
        )
    if package.destination != capabilities.destination:
        raise AdapterCapabilityError(
            "Publication package destination does not match the adapter destination."
        )
    if package.placement not in capabilities.supported_placements:
        raise AdapterCapabilityError(
            "Publication package placement is not supported by this adapter."
        )
    if package.media_kind not in capabilities.supported_media_kinds:
        raise AdapterCapabilityError(
            "Publication package media kind is not supported by this adapter."
        )


class RecordingPlatformAdapter:
    """Explicitly injected offline adapter for deterministic tests and development."""

    def __init__(
        self,
        *,
        destination: str,
        supported_placements: Iterable[str],
        supported_media_kinds: Iterable[str],
    ) -> None:
        self.destination = destination
        self._capabilities = AdapterCapabilities(
            destination=destination,
            supported_placements=frozenset(supported_placements),
            supported_media_kinds=frozenset(supported_media_kinds),
        )
        self._invocations: list[PublicationPackage] = []

    @property
    def invocations(self) -> tuple[PublicationPackage, ...]:
        """Return an immutable snapshot of exact packages received so far."""

        return tuple(self._invocations)

    def capabilities(self) -> AdapterCapabilities:
        return self._capabilities

    def publish(self, package: PublicationPackage) -> AdapterDeliveryResult:
        validate_adapter_package(self._capabilities, package)
        self._invocations.append(package)
        identity_digest = hashlib.sha256(
            package.idempotency_key.encode("utf-8")
        ).hexdigest()[:20]
        return AdapterDeliveryResult(
            destination=self.destination,
            success=True,
            external_publication_id=f"recording:{self.destination}:{identity_digest}",
            external_url=None,
            provider_status="recorded",
            retryable=False,
            metadata={"idempotency_key": package.idempotency_key},
        )
