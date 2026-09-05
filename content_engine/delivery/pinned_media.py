"""Application-layer bridge from an authoritative CP-001 package to media pins."""

from content_engine.delivery.errors import AdapterPermanentError
from content_engine.delivery.staging import PinnedMedia
from content_engine.models import PublicationJob
from content_engine.services.publications import (
    PublicationPackage, build_publication_package, validate_pinned_publication_artifact,
)


def resolve_pinned_media(package: PublicationPackage) -> tuple[PinnedMedia, ...]:
    """Reload the exact job, revalidate CP-001, and keep persisted slide order.

    PublicationPackage intentionally has no digest fields. This narrow application
    bridge resolves them without adding ORM dependencies to staging or the client.
    """
    job = PublicationJob.objects.get(pk=package.publication_job_id)
    if build_publication_package(job) != package:
        raise AdapterPermanentError("Publication package no longer matches its pinned job.")
    _, contract, paths, _ = validate_pinned_publication_artifact(job)
    entries = contract.get("slides", (contract,))
    return tuple(
        PinnedMedia(job.artifact_fingerprint, path,
                    entry.get("sha256", entry.get("artifact_sha256")),
                    "video/mp4" if job.media_kind == PublicationJob.MediaKind.VIDEO else "image/png")
        for path, entry in zip(paths, entries, strict=True)
    )
