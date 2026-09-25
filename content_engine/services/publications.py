"""Provider-neutral publication queue services.

This module persists and packages publication intent. It deliberately contains no
social client, credential, network, worker, or delivery implementation.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import PurePosixPath

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from content_engine.models import (
    CarouselRender,
    ContentItem,
    ContentRender,
    GraphicRender,
    PublicationJob,
    validate_relative_artifact_path,
)


@dataclass(frozen=True)
class PublicationPackage:
    """Stable input contract for a future platform adapter."""

    publication_job_id: int
    content_item_id: int
    destination: str
    placement: str
    media_kind: str
    artifact_paths: tuple[str, ...]
    manifest_path: str | None
    caption: str
    scheduled_for: datetime | None
    idempotency_key: str
    title: str
    visibility: str


def _require_safe_path(path: str, *, prefix: tuple[str, ...], suffix: str) -> None:
    try:
        validate_relative_artifact_path(path)
    except ValidationError as exc:
        raise ValidationError("Publication artifact path is unsafe.") from exc
    logical = PurePosixPath(path)
    if logical.parts[: len(prefix)] != prefix or logical.suffix.lower() != suffix:
        raise ValidationError("Publication artifact path is outside its governed root.")


def _require_sha256(value: str, *, label: str) -> None:
    if len(value) != 64 or value != value.lower():
        raise ValidationError(f"{label} must be a lowercase SHA-256 digest.")
    try:
        int(value, 16)
    except ValueError as exc:
        raise ValidationError(f"{label} must be a lowercase SHA-256 digest.") from exc


def _video_contract(render: ContentRender) -> tuple[dict, tuple[str, ...], None]:
    if render.status != ContentRender.Status.SUCCEEDED:
        raise ValidationError("Only a successful video render may be published.")
    if render.render_type != ContentRender.RenderType.VERTICAL_VIDEO:
        raise ValidationError("Unsupported video render type.")
    if not all(
        (
            render.renderer_name,
            render.renderer_version,
            render.width,
            render.height,
            render.fps,
            render.duration_ms,
            render.artifact_path,
            render.artifact_sha256,
            render.finished_at,
        )
    ):
        raise ValidationError("Video render persistence is incomplete.")
    if (render.width, render.height) != (1080, 1920):
        raise ValidationError("Vertical video publication requires a 1080x1920 render.")
    if timezone.is_naive(render.finished_at):
        raise ValidationError("Video render completion time must be timezone-aware.")
    _require_safe_path(
        render.artifact_path,
        prefix=("artifacts", "content", "renders"),
        suffix=".mp4",
    )
    _require_sha256(render.artifact_sha256, label="Video artifact hash")
    contract = {
        "artifact_id": render.pk,
        "artifact_path": render.artifact_path,
        "artifact_sha256": render.artifact_sha256,
        "content_item_id": render.content_item_id,
        "duration_ms": render.duration_ms,
        "fps": render.fps,
        "height": render.height,
        "media_kind": PublicationJob.MediaKind.VIDEO,
        "render_type": render.render_type,
        "renderer_name": render.renderer_name,
        "renderer_version": render.renderer_version,
        "width": render.width,
    }
    return contract, (render.artifact_path,), None


def _graphic_contract(render: GraphicRender) -> tuple[dict, tuple[str, ...], None]:
    render.full_clean()
    if not all(
        (
            render.renderer_name,
            render.renderer_version,
            render.width,
            render.height,
            render.file_size_bytes,
            render.artifact_path,
            render.sha256,
            render.surface,
        )
    ):
        raise ValidationError("Graphic render persistence is incomplete.")
    _require_safe_path(
        render.artifact_path,
        prefix=("artifacts", "content", "graphics"),
        suffix=".png",
    )
    _require_sha256(render.sha256, label="Graphic artifact hash")
    contract = {
        "artifact_id": render.pk,
        "artifact_path": render.artifact_path,
        "content_item_id": render.content_item_id,
        "file_size_bytes": render.file_size_bytes,
        "format": render.format,
        "height": render.height,
        "media_kind": PublicationJob.MediaKind.SINGLE_IMAGE,
        "renderer_name": render.renderer_name,
        "renderer_version": render.renderer_version,
        "sha256": render.sha256,
        "surface": render.surface,
        "width": render.width,
    }
    return contract, (render.artifact_path,), None


def _carousel_contract(render: CarouselRender) -> tuple[dict, tuple[str, ...], str]:
    render.full_clean()
    if not all(
        (
            render.carousel_format,
            render.slide_count,
            render.manifest_path,
            render.manifest_sha256,
            render.manifest_file_size_bytes,
            render.renderer_name,
            render.renderer_version,
        )
    ):
        raise ValidationError("Carousel render persistence is incomplete.")
    _require_safe_path(
        render.manifest_path,
        prefix=("artifacts", "content", "graphics"),
        suffix=".json",
    )
    if PurePosixPath(render.manifest_path).name != "manifest.json":
        raise ValidationError("Carousel manifest identity is invalid.")
    _require_sha256(render.manifest_sha256, label="Carousel manifest hash")

    # CarouselSlideRender.Meta already governs position/id ordering. Using the
    # related manager directly also honors a planner-side prefetch cache.
    slides = list(render.slides.all())
    if len(slides) != render.slide_count:
        raise ValidationError("Carousel slide count does not match its manifest metadata.")
    positions = [slide.position for slide in slides]
    if positions != list(range(render.slide_count)):
        raise ValidationError("Carousel slide positions must be unique and complete.")

    slide_contracts = []
    slide_paths = set()
    manifest_parent = PurePosixPath(render.manifest_path).parent
    for slide in slides:
        slide.full_clean()
        if not all(
            (
                slide.artifact_path,
                slide.width,
                slide.height,
                slide.sha256,
                slide.file_size_bytes,
                slide.role,
            )
        ):
            raise ValidationError("Carousel slide persistence is incomplete.")
        _require_safe_path(
            slide.artifact_path,
            prefix=("artifacts", "content", "graphics"),
            suffix=".png",
        )
        _require_sha256(slide.sha256, label="Carousel slide hash")
        logical_slide_path = PurePosixPath(slide.artifact_path)
        if logical_slide_path.parent != manifest_parent:
            raise ValidationError("Carousel slides must belong to the manifest directory.")
        if slide.artifact_path in slide_paths:
            raise ValidationError("Carousel slide artifact paths must be unique.")
        slide_paths.add(slide.artifact_path)
        slide_contracts.append(
            {
                "artifact_path": slide.artifact_path,
                "file_size_bytes": slide.file_size_bytes,
                "format": slide.format,
                "height": slide.height,
                "position": slide.position,
                "role": slide.role,
                "sha256": slide.sha256,
                "width": slide.width,
            }
        )

    contract = {
        "artifact_id": render.pk,
        "carousel_format": render.carousel_format,
        "content_item_id": render.content_item_id,
        "manifest_file_size_bytes": render.manifest_file_size_bytes,
        "manifest_path": render.manifest_path,
        "manifest_sha256": render.manifest_sha256,
        "media_kind": PublicationJob.MediaKind.CAROUSEL,
        "renderer_name": render.renderer_name,
        "renderer_version": render.renderer_version,
        "slide_count": render.slide_count,
        "slides": slide_contracts,
    }
    return contract, tuple(slide.artifact_path for slide in slides), render.manifest_path


def _artifact_contract(artifact):
    if isinstance(artifact, ContentRender) and artifact.pk is not None:
        return _video_contract(artifact)
    if isinstance(artifact, GraphicRender) and artifact.pk is not None:
        return _graphic_contract(artifact)
    if isinstance(artifact, CarouselRender) and artifact.pk is not None:
        return _carousel_contract(artifact)
    raise ValidationError("A persisted supported render artifact is required.")


def _locked_artifact(artifact):
    artifact_types = (ContentRender, GraphicRender, CarouselRender)
    if not isinstance(artifact, artifact_types) or artifact.pk is None:
        raise ValidationError("A persisted supported render artifact is required.")
    persisted = type(artifact).objects.select_for_update().filter(pk=artifact.pk).first()
    if persisted is None:
        raise ValidationError("A persisted supported render artifact is required.")
    return persisted


def _artifact_fingerprint(contract: dict) -> str:
    payload = json.dumps(contract, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _artifact_fields(artifact) -> dict:
    return {
        "render": artifact if isinstance(artifact, ContentRender) else None,
        "graphic_render": artifact if isinstance(artifact, GraphicRender) else None,
        "carousel_render": artifact if isinstance(artifact, CarouselRender) else None,
    }


def _publication_key(*, content_item_id, artifact, destination, placement) -> str:
    if isinstance(artifact, ContentRender):
        family = PublicationJob.MediaKind.VIDEO
    elif isinstance(artifact, GraphicRender):
        family = PublicationJob.MediaKind.SINGLE_IMAGE
    else:
        family = PublicationJob.MediaKind.CAROUSEL
    return (
        f"publication:v1:{content_item_id}:{family}:{artifact.pk}:"
        f"{destination}:{placement}"
    )


def _caption_from_content(content_item: ContentItem, explicit_caption: str | None) -> str:
    if explicit_caption is not None:
        caption = explicit_caption.strip()
    else:
        headline = (content_item.hook or content_item.title).strip()
        payload = content_item.structured_payload
        cta = ""
        if isinstance(payload, dict) and isinstance(payload.get("cta"), dict):
            value = payload["cta"].get("text")
            if isinstance(value, str):
                cta = value.strip()
        parts = [part for part in (headline, cta) if part]
        if parts and "magicscore" not in " ".join(parts).lower():
            parts.append("Magicscore.")
        caption = "\n\n".join(parts)
    if not caption:
        raise ValidationError("A publication caption is required for this content.")
    if any(ord(character) < 32 and character not in "\n\t" for character in caption):
        raise ValidationError("Publication caption contains unsupported control characters.")
    return caption


def _assert_content_and_artifact(content_item, artifact):
    if not isinstance(content_item, ContentItem) or content_item.pk is None:
        raise ValidationError("A persisted ContentItem is required.")
    contract, paths, manifest = _artifact_contract(artifact)
    if contract["content_item_id"] != content_item.pk:
        raise ValidationError("Publication artifact does not belong to the ContentItem.")
    return contract, paths, manifest


@transaction.atomic
def create_publication_job(
    *, content_item, artifact, destination, placement, caption_text=None,
    title_text=None, visibility=None
):
    """Create or return one deterministic draft intent without contacting a platform."""

    item_pk = getattr(content_item, "pk", None)
    locked_content = ContentItem.objects.select_for_update().filter(pk=item_pk).first()
    if locked_content is None:
        raise ValidationError("A persisted ContentItem is required.")
    artifact = _locked_artifact(artifact)
    contract, _, _ = _assert_content_and_artifact(locked_content, artifact)
    caption = _caption_from_content(locked_content, caption_text)
    title = title_text if title_text is not None else (
        locked_content.title if destination == PublicationJob.Destination.YOUTUBE else ""
    )
    if destination == PublicationJob.Destination.YOUTUBE and visibility is None:
        raise ValidationError("YouTube visibility must be explicitly supplied.")
    visibility = "" if visibility is None else visibility
    media_kind = contract["media_kind"]
    publication_key = _publication_key(
        content_item_id=locked_content.pk,
        artifact=artifact,
        destination=destination,
        placement=placement,
    )
    artifact_fields = _artifact_fields(artifact)
    artifact_field = next(name for name, value in artifact_fields.items() if value is not None)
    existing = PublicationJob.objects.select_for_update().filter(
        **{
            artifact_field: artifact,
            "destination": destination,
            "placement": placement,
        }
    ).first()
    if existing is not None:
        if (
            existing.content_item_id != locked_content.pk
            or existing.media_kind != media_kind
            or existing.caption_text != caption
            or existing.title_text != title
            or existing.visibility != visibility
        ):
            raise ValidationError("Existing publication intent conflicts with this request.")
        return existing

    job = PublicationJob(
        publication_key=publication_key,
        destination=destination,
        placement=placement,
        media_kind=media_kind,
        caption_text=caption,
        title_text=title,
        visibility=visibility,
        artifact_fingerprint=_artifact_fingerprint(contract),
        **artifact_fields,
    )
    job.save()
    return job


def _locked_job(job) -> PublicationJob:
    if not isinstance(job, PublicationJob) or job.pk is None:
        raise ValidationError("A persisted PublicationJob is required.")
    return PublicationJob.objects.select_for_update().get(pk=job.pk)


def _job_artifact(job: PublicationJob):
    selected = [
        artifact
        for artifact in (job.render, job.graphic_render, job.carousel_render)
        if artifact is not None
    ]
    if len(selected) != 1:
        raise ValidationError("Publication job does not pin exactly one artifact.")
    return selected[0]


def _assert_artifact_unchanged(job: PublicationJob):
    artifact = _job_artifact(job)
    contract, paths, manifest = _artifact_contract(artifact)
    if _artifact_fingerprint(contract) != job.artifact_fingerprint:
        raise ValidationError("Pinned publication artifact changed after selection.")
    return artifact, contract, paths, manifest


def validate_publication_artifact(*, content_item, artifact):
    """Validate one persisted artifact through the CP-001 publication contract."""

    return _assert_content_and_artifact(content_item, artifact)


def validate_pinned_publication_artifact(job):
    """Verify that an existing job still pins its original artifact contract."""

    if not isinstance(job, PublicationJob) or job.pk is None:
        raise ValidationError("A persisted PublicationJob is required.")
    return _assert_artifact_unchanged(job)


@transaction.atomic
def replace_publication_artifact(*, job, content_item, artifact):
    """Explicitly select a different artifact before human approval."""

    locked = _locked_job(job)
    if locked.status not in {
        PublicationJob.Status.DRAFT,
        PublicationJob.Status.READY_FOR_REVIEW,
    }:
        raise ValidationError("Approved publication artifacts cannot be replaced.")
    artifact = _locked_artifact(artifact)
    contract, _, _ = _assert_content_and_artifact(content_item, artifact)
    fields = _artifact_fields(artifact)
    locked.render = fields["render"]
    locked.graphic_render = fields["graphic_render"]
    locked.carousel_render = fields["carousel_render"]
    locked.media_kind = contract["media_kind"]
    locked.artifact_fingerprint = _artifact_fingerprint(contract)
    locked.publication_key = _publication_key(
        content_item_id=content_item.pk,
        artifact=artifact,
        destination=locked.destination,
        placement=locked.placement,
    )
    locked.save()
    return locked


@transaction.atomic
def update_publication_metadata(job, *, title_text, visibility):
    """Edit the governed snapshot explicitly before human approval."""
    locked = _locked_job(job)
    if locked.status not in {PublicationJob.Status.DRAFT, PublicationJob.Status.READY_FOR_REVIEW}:
        raise ValidationError("Approved publication metadata is immutable.")
    locked.title_text = title_text
    locked.visibility = visibility
    locked.save(update_fields=["title_text", "visibility", "updated_at"])
    return locked


@transaction.atomic
def submit_publication_job_for_review(job):
    locked = _locked_job(job)
    locked.status = PublicationJob.Status.READY_FOR_REVIEW
    locked.save(update_fields=["status", "updated_at"])
    return locked


@transaction.atomic
def approve_publication_job(job, *, approved_at=None):
    locked = _locked_job(job)
    _assert_artifact_unchanged(locked)
    selected_time = approved_at or timezone.now()
    if not isinstance(selected_time, datetime) or timezone.is_naive(selected_time):
        raise ValidationError("Approval timestamp must be timezone-aware.")
    locked.status = PublicationJob.Status.APPROVED
    locked.approved_at = selected_time
    locked.save(update_fields=["status", "approved_at", "updated_at"])
    return locked


@transaction.atomic
def schedule_publication_job(job, *, scheduled_for):
    if not isinstance(scheduled_for, datetime) or timezone.is_naive(scheduled_for):
        raise ValidationError("Scheduled publication time must be timezone-aware.")
    locked = _locked_job(job)
    if locked.status not in {
        PublicationJob.Status.APPROVED,
        PublicationJob.Status.SCHEDULED,
    }:
        raise ValidationError("Only approved pre-publication jobs may be scheduled.")
    _assert_artifact_unchanged(locked)
    locked.status = PublicationJob.Status.SCHEDULED
    locked.scheduled_for = scheduled_for
    locked.save(update_fields=["status", "scheduled_for", "updated_at"])
    return locked


@transaction.atomic
def cancel_publication_job(job):
    locked = _locked_job(job)
    locked.status = PublicationJob.Status.CANCELLED
    locked.save(update_fields=["status", "updated_at"])
    return locked


def build_publication_package(job) -> PublicationPackage:
    """Build an offline immutable adapter package from the exact pinned artifact."""

    if not isinstance(job, PublicationJob) or job.pk is None:
        raise ValidationError("A persisted PublicationJob is required.")
    persisted = PublicationJob.objects.get(pk=job.pk)
    if persisted.status not in {
        PublicationJob.Status.APPROVED,
        PublicationJob.Status.SCHEDULED,
        PublicationJob.Status.PUBLISHING,
    }:
        raise ValidationError("Publication package requires approved publishable content.")
    _, _, paths, manifest = _assert_artifact_unchanged(persisted)
    return PublicationPackage(
        publication_job_id=persisted.pk,
        content_item_id=persisted.content_item_id,
        destination=persisted.destination,
        placement=persisted.placement,
        media_kind=persisted.media_kind,
        artifact_paths=paths,
        manifest_path=manifest,
        caption=persisted.caption_text,
        title=persisted.title_text,
        visibility=persisted.visibility,
        scheduled_for=persisted.scheduled_for,
        idempotency_key=persisted.publication_key,
    )
