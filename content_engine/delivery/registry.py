"""Explicit, isolated registry for destination-owned platform adapters."""

from __future__ import annotations

from content_engine.delivery.adapters import PlatformAdapter
from content_engine.delivery.errors import AdapterConfigurationError
from content_engine.delivery.models import AdapterCapabilities
from content_engine.models import PublicationJob


class PlatformAdapterRegistry:
    """Hold at most one explicitly configured adapter per governed destination."""

    def __init__(self) -> None:
        self._adapters: dict[str, PlatformAdapter] = {}

    def register(self, adapter: PlatformAdapter) -> None:
        if not isinstance(adapter, PlatformAdapter):
            raise AdapterConfigurationError(
                "Registered adapters must implement the PlatformAdapter contract."
            )
        if adapter.destination not in PublicationJob.Destination.values:
            raise AdapterConfigurationError(
                f"Unsupported adapter destination: {adapter.destination!r}."
            )
        capabilities = adapter.capabilities()
        if not isinstance(capabilities, AdapterCapabilities):
            raise AdapterConfigurationError(
                "Platform adapters must declare AdapterCapabilities."
            )
        if capabilities.destination != adapter.destination:
            raise AdapterConfigurationError(
                "Adapter destination must match its declared capabilities."
            )
        if adapter.destination in self._adapters:
            raise AdapterConfigurationError(
                f"An adapter is already registered for {adapter.destination!r}."
            )
        self._adapters[adapter.destination] = adapter

    def get(self, destination: str) -> PlatformAdapter:
        try:
            return self._adapters[destination]
        except KeyError as exc:
            raise AdapterConfigurationError(
                f"No platform adapter is configured for {destination!r}."
            ) from exc

    def contains(self, destination: str) -> bool:
        return destination in self._adapters

    @property
    def registered_destinations(self) -> tuple[str, ...]:
        """Return an immutable deterministic snapshot for worker preflight checks."""

        return tuple(sorted(self._adapters))
