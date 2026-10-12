"""Staff review application services for planned publication selections.

This module is deliberately offline. It coordinates CP-001 publication transitions
and CP-002 temporal policy; it does not contain a delivery adapter or network call.
"""

from __future__ import annotations

import unicodedata
from collections import OrderedDict
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path, PurePosixPath
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Prefetch
from django.utils import timezone

from content_engine.models import (
    DailyContentPlan,
    DailyContentPlanItem,
    PublicationJob,
)
from content_engine.services.planning import (
    DailyContentPolicyV1,
    validate_daily_content_plan_time,
)
from content_engine.services.publications import (
    approve_publication_job,
    cancel_publication_job,
    schedule_publication_job,
    validate_pinned_publication_artifact,
)


REVIEW_QUEUE_PAGE_SIZE = 20
MAX_CAPTION_LENGTH = 5_000
_REVIEWABLE_JOB_STATUSES = {
    PublicationJob.Status.DRAFT,
    PublicationJob.Status.READY_FOR_REVIEW,
}
_ITEM_SELECT_RELATED = (
    "publication_job__render__content_item__primary_match",
    "publication_job__graphic_render__content_item__primary_match",
    "publication_job__carousel_render__content_item__primary_match",
)


@dataclass(frozen=True, slots=True)
class ReviewDestination:
    name: str
    placement: str
    status: str


@dataclass(frozen=True, slots=True)
class ReviewSlide:
    position: int
    number: int
    role: str
    dimensions: str


@dataclass(frozen=True, slots=True)
class ReviewArtifact:
    media_kind: str
    media_label: str
    publication_job_id: int
    renderer: str
    dimensions: str
    duration_seconds: str | None
    slide_count: int | None
    slides: tuple[ReviewSlide, ...]
    validation_error: str | None


@dataclass(frozen=True, slots=True)
class ReviewSelection:
    group_key: str
    slot_key: str
    slot_label: str
    scheduled_for: datetime
    scheduled_local_label: str
    scheduled_local_input: str
    rationale: str
    content_type: str
    content_type_label: str
    title: str
    hook: str
    caption: str
    decision: str
    is_reviewable: bool
    destinations: tuple[ReviewDestination, ...]
    artifact: ReviewArtifact


@dataclass(frozen=True, slots=True)
class ReviewPlan:
    id: int
    planning_date: date
    timezone: str
    policy_version: str
    status: str
    status_label: str
    reviewed_at: datetime | None
    reviewed_local_label: str | None
    selection_count: int
    job_count: int
    reviewed_count: int
    pending_count: int
    selections: tuple[ReviewSelection, ...]


@dataclass(frozen=True, slots=True)
class ReviewQueueRow:
    id: int
    planning_date: date
    timezone: str
    selection_count: int
    job_count: int
    reviewed_count: int
    pending_count: int
    slots: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ReviewQueuePage:
    rows: tuple[ReviewQueueRow, ...]
    number: int
    num_pages: int
    has_previous: bool
    previous_page_number: int | None
    has_next: bool
    next_page_number: int | None


@dataclass(frozen=True, slots=True)
class ReviewActionResult:
    plan_id: int
    group_key: str | None
    disposition: str
    plan_status: str


@dataclass(frozen=True, slots=True)
class ReviewArtifactFile:
    path: Path
    content_type: str
    filename: str


class ReviewArtifactUnavailable(Exception):
    """The persisted identity cannot safely resolve to a local preview file."""


def _item_queryset():
    return DailyContentPlanItem.objects.select_related(
        *_ITEM_SELECT_RELATED
    ).prefetch_related("publication_job__carousel_render__slides").order_by(
        "position", "id"
    )


def _group_items(items):
    grouped = OrderedDict()
    for item in items:
        grouped.setdefault(item.selection_group_key, []).append(item)
    return grouped


def _group_disposition(items):
    statuses = {item.publication_job.status for item in items}
    if statuses == {PublicationJob.Status.SCHEDULED}:
        return "scheduled"
    if statuses == {PublicationJob.Status.CANCELLED}:
        return "rejected"
    if statuses and statuses.issubset(_REVIEWABLE_JOB_STATUSES):
        return "pending"
    return "attention"


def _job_artifact_identity(job):
    if job.render_id:
        return job.media_kind, job.render_id, job.render.content_item_id
    if job.graphic_render_id:
        return job.media_kind, job.graphic_render_id, job.graphic_render.content_item_id
    if job.carousel_render_id:
        return job.media_kind, job.carousel_render_id, job.carousel_render.content_item_id
    return job.media_kind, None, None


def _group_has_one_artifact(items):
    return len(
        {_job_artifact_identity(item.publication_job) for item in items}
    ) == 1


def _artifact_from_group(items):
    job = items[0].publication_job
    error = None
    if not _group_has_one_artifact(items):
        error = "Editorial selection destinations do not share one pinned artifact."
    elif len({item.publication_job.artifact_fingerprint for item in items}) != 1:
        error = "Editorial selection destinations do not share one artifact fingerprint."

    if job.render_id:
        render = job.render
        return ReviewArtifact(
            media_kind=job.media_kind,
            media_label=job.get_media_kind_display(),
            publication_job_id=job.pk,
            renderer=f"{render.renderer_name} {render.renderer_version}",
            dimensions=f"{render.width} × {render.height}",
            duration_seconds=f"{render.duration_ms / 1000:g}",
            slide_count=None,
            slides=(),
            validation_error=error,
        )
    if job.graphic_render_id:
        render = job.graphic_render
        return ReviewArtifact(
            media_kind=job.media_kind,
            media_label=job.get_media_kind_display(),
            publication_job_id=job.pk,
            renderer=f"{render.renderer_name} {render.renderer_version}",
            dimensions=f"{render.width} × {render.height}",
            duration_seconds=None,
            slide_count=None,
            slides=(),
            validation_error=error,
        )

    render = job.carousel_render
    slides = tuple(
        ReviewSlide(
            position=slide.position,
            number=slide.position + 1,
            role=slide.get_role_display(),
            dimensions=f"{slide.width} × {slide.height}",
        )
        for slide in render.slides.all()
    )
    return ReviewArtifact(
        media_kind=job.media_kind,
        media_label=job.get_media_kind_display(),
        publication_job_id=job.pk,
        renderer=f"{render.renderer_name} {render.renderer_version}",
        dimensions=slides[0].dimensions if slides else "—",
        duration_seconds=None,
        slide_count=render.slide_count,
        slides=slides,
        validation_error=error,
    )


def _selection_from_items(plan, items):
    first = items[0]
    job = first.publication_job
    content_item = first.content_item
    zone = ZoneInfo(plan.timezone)
    local_time = first.scheduled_for.astimezone(zone)
    decision = _group_disposition(items)
    return ReviewSelection(
        group_key=first.selection_group_key,
        slot_key=first.slot_key,
        slot_label=first.slot_key.replace("_", " ").title(),
        scheduled_for=local_time,
        scheduled_local_label=local_time.strftime("%a, %d %b · %H:%M %Z"),
        scheduled_local_input=local_time.strftime("%Y-%m-%dT%H:%M"),
        rationale=first.get_rationale_code_display(),
        content_type=content_item.content_type,
        content_type_label=content_item.get_content_type_display(),
        title=content_item.title,
        hook=content_item.hook,
        caption=job.caption_text,
        decision=decision,
        is_reviewable=(
            decision == "pending"
            and plan.status == DailyContentPlan.Status.READY_FOR_REVIEW
        ),
        destinations=tuple(
            ReviewDestination(
                name=item.publication_job.get_destination_display(),
                placement=item.publication_job.get_placement_display(),
                status=item.publication_job.get_status_display(),
            )
            for item in items
        ),
        artifact=_artifact_from_group(items),
    )


def _review_plan_from_model(plan):
    items = list(plan.items.all())
    groups = _group_items(items)
    selections = tuple(
        _selection_from_items(plan, group_items) for group_items in groups.values()
    )
    reviewed = sum(
        selection.decision in {"scheduled", "rejected"} for selection in selections
    )
    pending = len(selections) - reviewed
    return ReviewPlan(
        id=plan.pk,
        planning_date=plan.planning_date,
        timezone=plan.timezone,
        policy_version=plan.policy_version,
        status=plan.status,
        status_label=plan.get_status_display(),
        reviewed_at=plan.reviewed_at,
        reviewed_local_label=(
            plan.reviewed_at.astimezone(ZoneInfo(plan.timezone)).strftime(
                "%d %b %Y, %H:%M %Z"
            )
            if plan.reviewed_at
            else None
        ),
        selection_count=len(selections),
        job_count=len(items),
        reviewed_count=reviewed,
        pending_count=pending,
        selections=selections,
    )


def get_review_plan(plan_id):
    """Return an immutable grouped presentation snapshot for one plan."""

    plan = DailyContentPlan.objects.prefetch_related(
        Prefetch("items", queryset=_item_queryset())
    ).get(pk=plan_id)
    return _review_plan_from_model(plan)


def get_review_queue(*, page=1):
    """Return one bounded page of plans currently requiring staff review."""

    queryset = DailyContentPlan.objects.filter(
        status=DailyContentPlan.Status.READY_FOR_REVIEW
    ).prefetch_related(
        Prefetch(
            "items",
            queryset=DailyContentPlanItem.objects.select_related(
                "publication_job"
            ).order_by("position", "id"),
        )
    ).order_by("-planning_date", "-id")
    selected_page = Paginator(queryset, REVIEW_QUEUE_PAGE_SIZE).get_page(page)
    rows = []
    for plan in selected_page.object_list:
        items = list(plan.items.all())
        groups = _group_items(items)
        reviewed = sum(
            _group_disposition(value) in {"scheduled", "rejected"}
            for value in groups.values()
        )
        pending = len(groups) - reviewed
        rows.append(
            ReviewQueueRow(
                id=plan.pk,
                planning_date=plan.planning_date,
                timezone=plan.timezone,
                selection_count=len(groups),
                job_count=len(items),
                reviewed_count=reviewed,
                pending_count=pending,
                slots=tuple(
                    dict.fromkeys(
                        item.slot_key.replace("_", " ").title() for item in items
                    )
                ),
            )
        )
    return ReviewQueuePage(
        rows=tuple(rows),
        number=selected_page.number,
        num_pages=selected_page.paginator.num_pages,
        has_previous=selected_page.has_previous(),
        previous_page_number=(
            selected_page.previous_page_number() if selected_page.has_previous() else None
        ),
        has_next=selected_page.has_next(),
        next_page_number=(
            selected_page.next_page_number() if selected_page.has_next() else None
        ),
    )


def _aware_now(value):
    selected = value or timezone.now()
    if not isinstance(selected, datetime) or timezone.is_naive(selected):
        raise ValidationError("Review time must be a timezone-aware datetime.")
    return selected


def parse_plan_local_datetime(value, *, timezone_name):
    """Convert an HTML datetime-local value without accepting DST ambiguity."""

    if not isinstance(value, str) or not value.strip():
        raise ValidationError("A planned local publication time is required.")
    try:
        parsed = datetime.fromisoformat(value.strip())
        zone = ZoneInfo(timezone_name)
    except (ValueError, TypeError, ZoneInfoNotFoundError) as exc:
        raise ValidationError("Planned publication time is invalid.") from exc
    if timezone.is_aware(parsed):
        raise ValidationError("Enter planned time in the plan's local timezone.")
    fold_zero = parsed.replace(tzinfo=zone, fold=0)
    fold_one = parsed.replace(tzinfo=zone, fold=1)
    if fold_zero.utcoffset() != fold_one.utcoffset():
        raise ValidationError("Planned publication time is ambiguous in this timezone.")
    round_trip = fold_zero.astimezone(ZoneInfo("UTC")).astimezone(zone)
    if round_trip.replace(tzinfo=None) != parsed:
        raise ValidationError("Planned publication time does not exist in this timezone.")
    return fold_zero


def _locked_plan(plan_id):
    try:
        return DailyContentPlan.objects.select_for_update().get(pk=plan_id)
    except (TypeError, ValueError, DailyContentPlan.DoesNotExist) as exc:
        raise ValidationError("A persisted DailyContentPlan is required.") from exc


def _locked_items(plan, *, group_key=None):
    queryset = DailyContentPlanItem.objects.select_for_update().filter(plan=plan)
    if group_key is not None:
        queryset = queryset.filter(selection_group_key=group_key)
    items = list(queryset.order_by("position", "id"))
    if group_key is not None and not items:
        raise ValidationError("The requested editorial selection does not belong to this plan.")
    job_ids = [item.publication_job_id for item in items]
    jobs = {
        job.pk: job
        for job in PublicationJob.objects.select_for_update().filter(
            pk__in=job_ids
        ).select_related(
            "render__content_item__primary_match",
            "graphic_render__content_item__primary_match",
            "carousel_render__content_item__primary_match",
        ).prefetch_related("carousel_render__slides")
    }
    if len(jobs) != len(items):
        raise ValidationError("Daily plan publication identity is incomplete.")
    for item in items:
        item.publication_job = jobs[item.publication_job_id]
    return items


def _require_review_plan(plan):
    if plan.policy_version != DailyContentPolicyV1.version:
        raise ValidationError("This review service does not support the plan policy version.")
    if plan.status != DailyContentPlan.Status.READY_FOR_REVIEW:
        raise ValidationError("Only a ready-for-review daily plan accepts review actions.")


def _require_pending_group(items):
    disposition = _group_disposition(items)
    if disposition == "pending" and all(
        item.publication_job.status == PublicationJob.Status.READY_FOR_REVIEW
        for item in items
    ):
        return
    if disposition == "pending":
        raise ValidationError("The selection contains a job outside the finalized review state.")
    raise ValidationError("The editorial selection already has a human decision.")


def _validate_approval(items, *, plan, now):
    _require_pending_group(items)
    if not _group_has_one_artifact(items):
        raise ValidationError(
            "Every destination in a selection must share one pinned artifact."
        )
    if len({item.publication_job.caption_text for item in items}) != 1:
        raise ValidationError(
            "Every destination in a selection must share one persisted caption."
        )
    times = {item.scheduled_for for item in items}
    if len(times) != 1:
        raise ValidationError("Every destination in a selection must share one planned time.")
    scheduled_for = times.pop()
    if scheduled_for <= now:
        raise ValidationError("Intended publication time must remain in the future.")
    for item in items:
        validate_daily_content_plan_time(
            item.content_item,
            scheduled_for=scheduled_for,
            planning_timezone=plan.timezone,
        )
        validate_pinned_publication_artifact(item.publication_job)
    return scheduled_for


def _approve_validated_items(items, *, scheduled_for, approved_at):
    for item in items:
        approved = approve_publication_job(
            item.publication_job,
            approved_at=approved_at,
        )
        schedule_publication_job(approved, scheduled_for=scheduled_for)


def _complete_locked_plan(plan, items, *, reviewed_at):
    dispositions = {
        _group_disposition(group_items)
        for group_items in _group_items(items).values()
    }
    if "pending" in dispositions:
        return plan
    if dispositions - {"scheduled", "rejected"}:
        raise ValidationError("Daily plan contains an incomplete review transition.")
    plan.status = DailyContentPlan.Status.REVIEWED
    plan.reviewed_at = reviewed_at
    plan.save(update_fields=["status", "reviewed_at", "updated_at"])
    return plan


@transaction.atomic
def finalize_review_if_complete(plan, *, now=None):
    """Mark a READY_FOR_REVIEW plan REVIEWED after every group is decided."""

    plan_id = getattr(plan, "pk", plan)
    selected_time = _aware_now(now)
    locked = _locked_plan(plan_id)
    if locked.status == DailyContentPlan.Status.REVIEWED:
        return locked
    _require_review_plan(locked)
    items = _locked_items(locked)
    return _complete_locked_plan(locked, items, reviewed_at=selected_time)


@transaction.atomic
def approve_selection_group(plan_id, group_key, *, now=None):
    """Atomically approve and schedule every destination in one selection."""

    selected_time = _aware_now(now)
    plan = _locked_plan(plan_id)
    items = _locked_items(plan, group_key=group_key)
    disposition = _group_disposition(items)
    if disposition == "scheduled":
        if plan.status == DailyContentPlan.Status.READY_FOR_REVIEW:
            all_items = _locked_items(plan)
            _complete_locked_plan(plan, all_items, reviewed_at=selected_time)
        return ReviewActionResult(plan.pk, group_key, "already_scheduled", plan.status)
    if disposition == "rejected":
        raise ValidationError("A rejected editorial selection cannot be approved.")
    _require_review_plan(plan)
    scheduled_for = _validate_approval(items, plan=plan, now=selected_time)
    _approve_validated_items(
        items,
        scheduled_for=scheduled_for,
        approved_at=selected_time,
    )
    items = _locked_items(plan)
    _complete_locked_plan(plan, items, reviewed_at=selected_time)
    return ReviewActionResult(plan.pk, group_key, "scheduled", plan.status)


@transaction.atomic
def approve_daily_plan(plan_id, *, now=None):
    """Approve every pending selection only after validating the complete plan."""

    selected_time = _aware_now(now)
    plan = _locked_plan(plan_id)
    items = _locked_items(plan)
    groups = _group_items(items)
    pending = []
    for group_key, group_items in groups.items():
        disposition = _group_disposition(group_items)
        if disposition == "pending":
            pending.append(
                (
                    group_key,
                    group_items,
                    _validate_approval(group_items, plan=plan, now=selected_time),
                )
            )
        elif disposition not in {"scheduled", "rejected"}:
            raise ValidationError("Daily plan contains an inconsistent selection state.")

    if not pending:
        if plan.status == DailyContentPlan.Status.REVIEWED:
            return ReviewActionResult(plan.pk, None, "already_reviewed", plan.status)
        _require_review_plan(plan)
        _complete_locked_plan(plan, items, reviewed_at=selected_time)
        return ReviewActionResult(plan.pk, None, "reviewed", plan.status)

    _require_review_plan(plan)
    for _, group_items, scheduled_for in pending:
        _approve_validated_items(
            group_items,
            scheduled_for=scheduled_for,
            approved_at=selected_time,
        )
    items = _locked_items(plan)
    _complete_locked_plan(plan, items, reviewed_at=selected_time)
    return ReviewActionResult(plan.pk, None, "scheduled_all", plan.status)


@transaction.atomic
def reject_selection_group(plan_id, group_key, *, now=None):
    """Atomically cancel every pending destination in one editorial selection."""

    selected_time = _aware_now(now)
    plan = _locked_plan(plan_id)
    items = _locked_items(plan, group_key=group_key)
    disposition = _group_disposition(items)
    if disposition == "rejected":
        if plan.status == DailyContentPlan.Status.READY_FOR_REVIEW:
            all_items = _locked_items(plan)
            _complete_locked_plan(plan, all_items, reviewed_at=selected_time)
        return ReviewActionResult(plan.pk, group_key, "already_rejected", plan.status)
    if disposition == "scheduled":
        raise ValidationError("A scheduled editorial selection cannot be rejected.")
    _require_review_plan(plan)
    _require_pending_group(items)
    for item in items:
        cancel_publication_job(item.publication_job)
    items = _locked_items(plan)
    _complete_locked_plan(plan, items, reviewed_at=selected_time)
    return ReviewActionResult(plan.pk, group_key, "rejected", plan.status)


def _validated_caption(value):
    if not isinstance(value, str):
        raise ValidationError("A publication caption is required.")
    caption = value.strip()
    if not caption:
        raise ValidationError("A publication caption is required.")
    if len(caption) > MAX_CAPTION_LENGTH:
        raise ValidationError(
            f"Publication caption must be at most {MAX_CAPTION_LENGTH} characters."
        )
    if any(
        unicodedata.category(character) == "Cc" and character not in "\n\t"
        for character in caption
    ):
        raise ValidationError("Publication caption contains unsupported control characters.")
    return caption


@transaction.atomic
def update_selection_caption(plan_id, group_key, caption_text):
    """Update every still-reviewable destination to one identical caption."""

    plan = _locked_plan(plan_id)
    _require_review_plan(plan)
    items = _locked_items(plan, group_key=group_key)
    _require_pending_group(items)
    caption = _validated_caption(caption_text)
    for item in items:
        job = item.publication_job
        job.caption_text = caption
        job.save(update_fields=["caption_text", "updated_at"])
    return ReviewActionResult(plan.pk, group_key, "caption_updated", plan.status)


@transaction.atomic
def update_selection_planned_time(
    plan_id, group_key, scheduled_for, *, now=None
):
    """Update group intent without scheduling any PublicationJob."""

    selected_time = _aware_now(now)
    if not isinstance(scheduled_for, datetime) or timezone.is_naive(scheduled_for):
        raise ValidationError("Planned publication time must be timezone-aware.")
    plan = _locked_plan(plan_id)
    _require_review_plan(plan)
    items = _locked_items(plan, group_key=group_key)
    _require_pending_group(items)
    try:
        zone = ZoneInfo(plan.timezone)
    except (ZoneInfoNotFoundError, ValueError, TypeError) as exc:
        raise ValidationError("Plan timezone is invalid.") from exc
    if scheduled_for.astimezone(zone).date() != plan.planning_date:
        raise ValidationError("Planned publication time must remain on the plan's local date.")
    if scheduled_for <= selected_time:
        raise ValidationError("Planned publication time must remain in the future.")
    for item in items:
        validate_daily_content_plan_time(
            item.content_item,
            scheduled_for=scheduled_for,
            planning_timezone=plan.timezone,
        )
    for item in items:
        item.scheduled_for = scheduled_for
        item.save(update_fields=["scheduled_for"])
    return ReviewActionResult(plan.pk, group_key, "time_updated", plan.status)


def resolve_review_artifact(job_id, *, position=None, artifact_root=None):
    """Resolve one trusted pinned preview identity beneath the configured root."""

    try:
        job = PublicationJob.objects.select_related(
            "render",
            "graphic_render",
            "carousel_render",
            "daily_plan_item__plan",
        ).prefetch_related("carousel_render__slides").get(
            pk=job_id,
            daily_plan_item__isnull=False,
        )
    except (TypeError, ValueError, PublicationJob.DoesNotExist) as exc:
        raise ReviewArtifactUnavailable("Preview artifact was not found.") from exc

    try:
        _, _, paths, _ = validate_pinned_publication_artifact(job)
    except ValidationError as exc:
        raise ReviewArtifactUnavailable("Pinned preview identity is no longer valid.") from exc

    if job.media_kind == PublicationJob.MediaKind.CAROUSEL:
        if position is None:
            raise ReviewArtifactUnavailable("A persisted carousel slide position is required.")
        slide = next(
            (slide for slide in job.carousel_render.slides.all() if slide.position == position),
            None,
        )
        if slide is None or slide.artifact_path not in paths:
            raise ReviewArtifactUnavailable("Carousel slide was not found.")
        logical_path = slide.artifact_path
        content_type = "image/png"
    else:
        if position is not None:
            raise ReviewArtifactUnavailable("This artifact does not have slide positions.")
        logical_path = paths[0]
        content_type = (
            "video/mp4"
            if job.media_kind == PublicationJob.MediaKind.VIDEO
            else "image/png"
        )

    root = Path(artifact_root or settings.BASE_DIR).resolve()
    logical = PurePosixPath(logical_path)
    candidate = (root / Path(*logical.parts)).resolve()
    if not candidate.is_relative_to(root) or not candidate.is_file():
        raise ReviewArtifactUnavailable("Preview artifact file is unavailable.")
    return ReviewArtifactFile(
        path=candidate,
        content_type=content_type,
        filename=candidate.name,
    )
