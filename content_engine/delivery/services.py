"""Narrow application service for preparing and invoking platform delivery."""

from __future__ import annotations

from django.core.exceptions import ValidationError

from content_engine.delivery.adapters import validate_adapter_package
from content_engine.delivery.errors import AdapterConfigurationError
from content_engine.delivery.models import AdapterDeliveryResult, PreparedDelivery
from content_engine.delivery.registry import PlatformAdapterRegistry
from content_engine.models import PublicationJob
from content_engine.services.publications import build_publication_package


def prepare_publication_delivery(
    job: PublicationJob, registry: PlatformAdapterRegistry
) -> PreparedDelivery:
    """Prepare only a scheduled job; do not claim it or mutate its state."""

    if not isinstance(job, PublicationJob) or job.pk is None:
        raise ValidationError("A persisted PublicationJob is required for delivery.")
    persisted = PublicationJob.objects.filter(pk=job.pk).first()
    if persisted is None:
        raise ValidationError("A persisted PublicationJob is required for delivery.")
    if persisted.status != PublicationJob.Status.SCHEDULED:
        raise ValidationError("Only scheduled publication jobs are delivery-ready.")

    package = build_publication_package(persisted)
    adapter = registry.get(package.destination)
    validate_adapter_package(adapter.capabilities(), package)
    return PreparedDelivery(package=package, adapter=adapter)


def prepare_claimed_publication_delivery(
    job: PublicationJob, registry: PlatformAdapterRegistry
) -> PreparedDelivery:
    """Rebuild and validate the exact CP-001 package for a claimed worker job."""

    if not isinstance(job, PublicationJob) or job.pk is None:
        raise ValidationError("A persisted PublicationJob is required for delivery.")
    persisted = PublicationJob.objects.filter(pk=job.pk).first()
    if persisted is None:
        raise ValidationError("A persisted PublicationJob is required for delivery.")
    if persisted.status != PublicationJob.Status.PUBLISHING:
        raise ValidationError("Only claimed publishing jobs are worker-delivery-ready.")

    package = build_publication_package(persisted)
    adapter = registry.get(package.destination)
    validate_adapter_package(adapter.capabilities(), package)
    return PreparedDelivery(package=package, adapter=adapter)


def deliver_with_adapter(
    job: PublicationJob, registry: PlatformAdapterRegistry
) -> AdapterDeliveryResult:
    """Invoke a configured adapter without platform branching or job mutation."""

    prepared = prepare_publication_delivery(job, registry)
    result = prepared.adapter.publish(prepared.package)
    if not isinstance(result, AdapterDeliveryResult):
        raise AdapterConfigurationError(
            "Platform adapters must return an AdapterDeliveryResult."
        )
    if result.destination != prepared.destination:
        raise AdapterConfigurationError(
            "Adapter result destination does not match the publication package."
        )
    return result
