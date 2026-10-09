from __future__ import annotations

from provider_data.adapters.base import ProviderAdapter


class AdapterRegistry:
    def __init__(self):
        self._types: dict[str, type[ProviderAdapter]] = {}

    def register(self, adapter_type: type[ProviderAdapter]):
        slug = adapter_type.slug
        if not slug:
            raise ValueError("Adapter slug is required")
        previous = self._types.get(slug)
        if previous is not None and previous is not adapter_type:
            raise ValueError(f"Duplicate provider adapter: {slug}")
        self._types[slug] = adapter_type
        return adapter_type

    def create(self, slug: str, **kwargs) -> ProviderAdapter:
        try:
            adapter_type = self._types[slug]
        except KeyError as exc:
            raise KeyError(f"No adapter registered for {slug}") from exc
        return adapter_type(**kwargs)

    def slugs(self):
        return tuple(sorted(self._types))


registry = AdapterRegistry()


def load_builtin_adapters():
    # Import side effects are intentionally centralized and idempotent.
    from provider_data.adapters import api_football  # noqa: F401
    from provider_data.adapters import bsd_football  # noqa: F401
    from provider_data.adapters import goal_api  # noqa: F401
    from provider_data.adapters import highlightly  # noqa: F401
    return registry
