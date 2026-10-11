from __future__ import annotations

from dataclasses import dataclass

from django.utils import timezone

from provider_data.models import (
    ProviderEntityIdentifier,
    ProviderEntityLink,
)


@dataclass(frozen=True)
class IdentifierTouchResult:
    status: str
    identifier_id: int | None
    existing_entity_link_id: int | None = None


def touch_provider_identifier(
    entity_link: ProviderEntityLink,
    namespace: str,
    external_id,
    *,
    is_primary: bool = False,
    metadata: dict | None = None,
    seen_at=None,
) -> IdentifierTouchResult:
    """
    Idempotently attach one identifier namespace to ProviderEntityLink.

    Never silently remaps an identifier already owned by another entity.
    """
    value = str(external_id or "").strip()
    namespace = str(namespace or "").strip()

    if not value or not namespace:
        return IdentifierTouchResult(
            status="empty",
            identifier_id=None,
        )

    seen_at = seen_at or timezone.now()

    existing = (
        ProviderEntityIdentifier.objects
        .filter(
            provider=entity_link.provider,
            entity_type=entity_link.entity_type,
            namespace=namespace,
            external_id=value,
        )
        .first()
    )

    if existing is not None:
        if existing.entity_link_id != entity_link.pk:
            return IdentifierTouchResult(
                status="collision",
                identifier_id=existing.pk,
                existing_entity_link_id=existing.entity_link_id,
            )

        changed = []

        existing.last_seen_at = seen_at
        changed.append("last_seen_at")

        if is_primary and not existing.is_primary:
            existing.is_primary = True
            changed.append("is_primary")

        merged = {
            **(existing.metadata or {}),
            **(metadata or {}),
        }

        if merged != (existing.metadata or {}):
            existing.metadata = merged
            changed.append("metadata")

        existing.save(update_fields=changed)

        return IdentifierTouchResult(
            status="existing",
            identifier_id=existing.pk,
        )

    obj = ProviderEntityIdentifier.objects.create(
        provider=entity_link.provider,
        entity_type=entity_link.entity_type,
        entity_link=entity_link,
        namespace=namespace,
        external_id=value,
        is_primary=is_primary,
        first_seen_at=seen_at,
        last_seen_at=seen_at,
        metadata=metadata or {},
    )

    return IdentifierTouchResult(
        status="created",
        identifier_id=obj.pk,
    )
