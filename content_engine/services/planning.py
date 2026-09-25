"""Deterministic, offline daily editorial planning for persisted render artifacts."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone as datetime_timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from content_engine.models import (
    CarouselRender,
    ContentItem,
    ContentRender,
    DailyContentPlan,
    DailyContentPlanItem,
    GraphicRender,
    PublicationJob,
)
from content_engine.services.publications import (
    create_publication_job,
    submit_publication_job_for_review,
    validate_pinned_publication_artifact,
    validate_publication_artifact,
)
from football.application.matches import normalize_public_status


@dataclass(frozen=True, slots=True)
class PublicationTarget:
    destination: str
    placement: str
    visibility: str | None = None


@dataclass(frozen=True, slots=True)
class EditorialSlot:
    key: str
    local_time: time
    media_kind: str
    preferred_content_types: tuple[str, ...]
    targets: tuple[PublicationTarget, ...]
    maximum_selections: int


class DailyContentPolicyV1:
    """Immutable V1 editorial defaults; this is not a database rules engine."""

    version = "v1"
    minimum_pre_match_lead = timedelta(hours=2)
    post_match_freshness = timedelta(hours=36)
    content_lookback = timedelta(days=30)
    candidate_limit = 250
    artifact_limit = 1000

    slots = (
        EditorialSlot(
            key="morning_video",
            local_time=time(9, 0),
            media_kind=PublicationJob.MediaKind.VIDEO,
            preferred_content_types=(
                ContentItem.ContentType.PREDICTION_OF_DAY,
                ContentItem.ContentType.MATCH_PREVIEW,
                ContentItem.ContentType.STAT_BATTLE,
                ContentItem.ContentType.POST_MATCH_RECAP,
                ContentItem.ContentType.WEEKEND_RADAR,
                ContentItem.ContentType.ROUND_IN_60,
            ),
            targets=(
                PublicationTarget(
                    PublicationJob.Destination.INSTAGRAM,
                    PublicationJob.Placement.REEL,
                ),
                PublicationTarget(
                    PublicationJob.Destination.FACEBOOK,
                    PublicationJob.Placement.REEL,
                ),
                PublicationTarget(
                    PublicationJob.Destination.TIKTOK,
                    PublicationJob.Placement.VIDEO,
                ),
                PublicationTarget(
                    PublicationJob.Destination.YOUTUBE,
                    PublicationJob.Placement.SHORT,
                ),
            ),
            maximum_selections=1,
        ),
        EditorialSlot(
            key="afternoon_single_image",
            local_time=time(14, 0),
            media_kind=PublicationJob.MediaKind.SINGLE_IMAGE,
            preferred_content_types=(
                ContentItem.ContentType.PREDICTION_OF_DAY,
                ContentItem.ContentType.MATCH_PREVIEW,
                ContentItem.ContentType.STAT_BATTLE,
            ),
            targets=(
                PublicationTarget(
                    PublicationJob.Destination.INSTAGRAM,
                    PublicationJob.Placement.FEED,
                ),
                PublicationTarget(
                    PublicationJob.Destination.FACEBOOK,
                    PublicationJob.Placement.FEED,
                ),
            ),
            maximum_selections=1,
        ),
        EditorialSlot(
            key="evening_carousel",
            local_time=time(19, 0),
            media_kind=PublicationJob.MediaKind.CAROUSEL,
            preferred_content_types=(
                ContentItem.ContentType.WEEKEND_RADAR,
                ContentItem.ContentType.ROUND_IN_60,
            ),
            targets=(
                PublicationTarget(
                    PublicationJob.Destination.INSTAGRAM,
                    PublicationJob.Placement.CAROUSEL,
                ),
            ),
            maximum_selections=1,
        ),
    )


@dataclass(frozen=True, slots=True)
class DailyContentPlanResult:
    plan: DailyContentPlan
    items: tuple[DailyContentPlanItem, ...]


@dataclass(frozen=True, slots=True)
class _Candidate:
    content_item: ContentItem
    artifact: object
    temporal_rank: float
    reason: str


_PRE_MATCH_TYPES = {
    ContentItem.ContentType.PREDICTION_OF_DAY,
    ContentItem.ContentType.MATCH_PREVIEW,
    ContentItem.ContentType.STAT_BATTLE,
}
_POST_MATCH_TYPES = {ContentItem.ContentType.POST_MATCH_RECAP}


def _aware_now(value):
    selected = value or timezone.now()
    if not isinstance(selected, datetime) or timezone.is_naive(selected):
        raise ValidationError("Planner now must be a timezone-aware datetime.")
    return selected.astimezone(datetime_timezone.utc)


def _planning_zone(timezone_name=None):
    selected = timezone_name or settings.CONTENT_PLANNING_TIMEZONE
    try:
        return selected, ZoneInfo(selected)
    except (ZoneInfoNotFoundError, ValueError, TypeError) as exc:
        raise ValidationError("Planning timezone must be a valid IANA timezone.") from exc


def _plan_key(planning_date, timezone_name, policy):
    return (
        f"daily-content-plan:{planning_date.isoformat()}:"
        f"{timezone_name}:{policy.version}"
    )


def _planned_time(planning_date, slot, zone):
    return datetime.combine(planning_date, slot.local_time, tzinfo=zone)


def _parse_persisted_datetime(value):
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if timezone.is_naive(parsed):
        return None
    return parsed.astimezone(datetime_timezone.utc)


def _canonical_kickoff_matches_payload(item, kickoff):
    payload = item.structured_payload
    if not isinstance(payload, dict):
        return False
    match = payload.get("match")
    if not isinstance(match, dict) or match.get("id") != item.primary_match_id:
        return False
    persisted = _parse_persisted_datetime(match.get("kickoff_at"))
    return persisted is not None and persisted == kickoff


def _temporal_eligibility(
    item, *, scheduled_for, planning_timezone, policy
):
    """Return (eligible, rank_seconds, reason) from persisted structured timing."""

    content_type = item.content_type
    if content_type in _PRE_MATCH_TYPES:
        match = item.primary_match
        kickoff = getattr(match, "start_timestamp", None)
        if (
            kickoff is None
            or timezone.is_naive(kickoff)
            or normalize_public_status(match.status) != "scheduled"
        ):
            return None
        kickoff = kickoff.astimezone(datetime_timezone.utc)
        if not _canonical_kickoff_matches_payload(item, kickoff):
            return None
        lead = kickoff - scheduled_for.astimezone(datetime_timezone.utc)
        if lead < policy.minimum_pre_match_lead:
            return None
        reason = (
            DailyContentPlanItem.RationaleCode.DAILY_PREDICTION
            if content_type == ContentItem.ContentType.PREDICTION_OF_DAY
            else DailyContentPlanItem.RationaleCode.PRE_MATCH_PRIORITY
        )
        return lead.total_seconds(), reason

    if content_type in _POST_MATCH_TYPES:
        match = item.primary_match
        kickoff = getattr(match, "start_timestamp", None)
        if (
            kickoff is None
            or timezone.is_naive(kickoff)
            or normalize_public_status(match.status) != "finished"
        ):
            return None
        kickoff = kickoff.astimezone(datetime_timezone.utc)
        if not _canonical_kickoff_matches_payload(item, kickoff):
            return None
        age = scheduled_for.astimezone(datetime_timezone.utc) - kickoff
        if age < timedelta(0) or age > policy.post_match_freshness:
            return None
        return (
            age.total_seconds(),
            DailyContentPlanItem.RationaleCode.RECENT_POST_MATCH,
        )

    payload = item.structured_payload
    if not isinstance(payload, dict):
        return None
    if content_type == ContentItem.ContentType.WEEKEND_RADAR:
        radar = payload.get("weekend_radar")
        if not isinstance(radar, dict) or radar.get("timezone") != planning_timezone:
            return None
        start = _parse_persisted_datetime(radar.get("weekend_start"))
        end = _parse_persisted_datetime(radar.get("weekend_end"))
        selected = scheduled_for.astimezone(datetime_timezone.utc)
        if start is None or end is None or not start <= selected < end:
            return None
        return (
            (selected - start).total_seconds(),
            DailyContentPlanItem.RationaleCode.WEEKEND_RADAR,
        )

    if content_type == ContentItem.ContentType.ROUND_IN_60:
        recap = payload.get("round_in_60")
        results = recap.get("result_matches") if isinstance(recap, dict) else None
        if not isinstance(results, list) or not results:
            return None
        kickoffs = [
            _parse_persisted_datetime(result.get("kickoff"))
            for result in results
            if isinstance(result, dict)
        ]
        if len(kickoffs) != len(results) or any(value is None for value in kickoffs):
            return None
        latest = max(kickoffs)
        age = scheduled_for.astimezone(datetime_timezone.utc) - latest
        if age < timedelta(0) or age > policy.post_match_freshness:
            return None
        return age.total_seconds(), DailyContentPlanItem.RationaleCode.ROUND_RECAP

    return None


def validate_daily_content_plan_time(
    content_item, *, scheduled_for, planning_timezone
):
    """Revalidate one intended time through the CP-002 V1 temporal policy."""

    if not isinstance(content_item, ContentItem) or content_item.pk is None:
        raise ValidationError("A persisted ContentItem is required.")
    if not isinstance(scheduled_for, datetime) or timezone.is_naive(scheduled_for):
        raise ValidationError("Planned publication time must be timezone-aware.")
    _planning_zone(planning_timezone)
    result = _temporal_eligibility(
        content_item,
        scheduled_for=scheduled_for,
        planning_timezone=planning_timezone,
        policy=DailyContentPolicyV1,
    )
    if result is None:
        raise ValidationError("Daily plan content is no longer temporally eligible.")
    return result


def _valid_artifact_map(items, media_kind, policy):
    item_ids = [item.pk for item in items]
    if not item_ids:
        return {}
    if media_kind == PublicationJob.MediaKind.VIDEO:
        artifacts = ContentRender.objects.filter(
            content_item_id__in=item_ids,
            status=ContentRender.Status.SUCCEEDED,
        ).order_by("content_item_id", "-created_at", "-id")[: policy.artifact_limit]
    elif media_kind == PublicationJob.MediaKind.SINGLE_IMAGE:
        artifacts = GraphicRender.objects.filter(
            content_item_id__in=item_ids,
            surface=GraphicRender.Surface.POST,
        ).order_by("content_item_id", "-created_at", "-id")[: policy.artifact_limit]
    else:
        artifacts = CarouselRender.objects.filter(
            content_item_id__in=item_ids,
        ).prefetch_related("slides").order_by(
            "content_item_id", "-created_at", "-id"
        )[: policy.artifact_limit]

    by_item = {item.pk: item for item in items}
    selected = {}
    for artifact in artifacts:
        if artifact.content_item_id in selected:
            continue
        item = by_item[artifact.content_item_id]
        try:
            validate_publication_artifact(content_item=item, artifact=artifact)
        except ValidationError:
            continue
        selected[artifact.content_item_id] = artifact
    return selected


def _artifact_lookup(artifact):
    if isinstance(artifact, ContentRender):
        return "render_id"
    if isinstance(artifact, GraphicRender):
        return "graphic_render_id"
    return "carousel_render_id"


def _existing_jobs(candidates):
    maps = {}
    for artifact_type, field in (
        (ContentRender, "render_id"),
        (GraphicRender, "graphic_render_id"),
        (CarouselRender, "carousel_render_id"),
    ):
        ids = [
            candidate.artifact.pk
            for candidate in candidates
            if isinstance(candidate.artifact, artifact_type)
        ]
        if not ids:
            continue
        for job in PublicationJob.objects.filter(**{f"{field}__in": ids}):
            maps[(field, getattr(job, field), job.destination, job.placement)] = job
    return maps


def _candidate_targets(candidate, slot, jobs, attached_job_ids):
    field = _artifact_lookup(candidate.artifact)
    available = []
    for target in slot.targets:
        existing = jobs.get(
            (field, candidate.artifact.pk, target.destination, target.placement)
        )
        if existing is None:
            available.append(target)
        elif (
            existing.status
            in {PublicationJob.Status.DRAFT, PublicationJob.Status.READY_FOR_REVIEW}
            and existing.pk not in attached_job_ids
        ):
            available.append(target)
    return tuple(available)


def _candidate_sort_key(candidate, slot):
    item = candidate.content_item
    return (
        slot.preferred_content_types.index(item.content_type),
        candidate.temporal_rank,
        -item.created_at.timestamp(),
        item.content_key,
        -candidate.artifact.created_at.timestamp(),
        -candidate.artifact.pk,
    )


def _load_result(plan):
    items = tuple(
        plan.items.select_related(
            "publication_job__render__content_item",
            "publication_job__graphic_render__content_item",
            "publication_job__carousel_render__content_item",
        ).order_by("position", "id")
    )
    return DailyContentPlanResult(plan=plan, items=items)


@transaction.atomic
def build_daily_content_plan(
    *, planning_date, now=None, timezone_name=None
):
    """Build or return one idempotent DRAFT plan from already persisted artifacts."""

    if not isinstance(planning_date, date) or isinstance(planning_date, datetime):
        raise ValidationError("planning_date must be a calendar date.")
    now = _aware_now(now)
    timezone_name, zone = _planning_zone(timezone_name)
    policy = DailyContentPolicyV1
    key = _plan_key(planning_date, timezone_name, policy)

    plan = DailyContentPlan.objects.select_for_update().filter(plan_key=key).first()
    if plan is not None:
        return _load_result(plan)
    try:
        with transaction.atomic():
            plan = DailyContentPlan.objects.create(
                plan_key=key,
                planning_date=planning_date,
                timezone=timezone_name,
                policy_version=policy.version,
            )
    except IntegrityError:
        plan = DailyContentPlan.objects.select_for_update().get(plan_key=key)
        return _load_result(plan)

    slot_times = {
        slot.key: _planned_time(planning_date, slot, zone) for slot in policy.slots
    }
    active_slots = [slot for slot in policy.slots if slot_times[slot.key] > now]
    if not active_slots:
        return _load_result(plan)

    supported_types = {
        content_type
        for slot in active_slots
        for content_type in slot.preferred_content_types
    }
    items = list(
        ContentItem.objects.filter(
            content_type__in=supported_types,
            created_at__gte=now - policy.content_lookback,
        )
        .select_related("primary_match")
        .order_by("-created_at", "-id")[: policy.candidate_limit]
    )

    candidates_by_slot = {}
    all_candidates = []
    for slot in active_slots:
        relevant = [item for item in items if item.content_type in slot.preferred_content_types]
        artifacts = _valid_artifact_map(relevant, slot.media_kind, policy)
        candidates = []
        for item in relevant:
            artifact = artifacts.get(item.pk)
            if artifact is None:
                continue
            temporal = _temporal_eligibility(
                item,
                scheduled_for=slot_times[slot.key],
                planning_timezone=timezone_name,
                policy=policy,
            )
            if temporal is None:
                continue
            temporal_rank, reason = temporal
            candidates.append(_Candidate(item, artifact, temporal_rank, reason))
        candidates.sort(key=lambda candidate: _candidate_sort_key(candidate, slot))
        candidates_by_slot[slot.key] = candidates
        all_candidates.extend(candidates)

    jobs = _existing_jobs(all_candidates)
    attached_job_ids = set(
        DailyContentPlanItem.objects.filter(
            publication_job_id__in=[job.pk for job in jobs.values()]
        ).values_list("publication_job_id", flat=True)
    )
    used_match_ids = set()
    position = 0
    for slot in active_slots:
        selection_count = 0
        candidates = candidates_by_slot[slot.key]
        diverse = [
            candidate
            for candidate in candidates
            if candidate.content_item.primary_match_id not in used_match_ids
            or candidate.content_item.content_type
            in {ContentItem.ContentType.WEEKEND_RADAR, ContentItem.ContentType.ROUND_IN_60}
        ]
        ordered = diverse + [candidate for candidate in candidates if candidate not in diverse]
        for candidate in ordered:
            targets = _candidate_targets(candidate, slot, jobs, attached_job_ids)
            if not targets:
                continue
            reason = candidate.reason
            if candidate not in diverse:
                reason = DailyContentPlanItem.RationaleCode.FALLBACK_AVAILABLE_CONTENT
            selection_group = (
                f"daily-content-selection:{policy.version}:{planning_date.isoformat()}:"
                f"{timezone_name}:"
                f"{slot.key}:{slot.media_kind}:{candidate.artifact.pk}"
            )
            created_jobs = []
            for target in targets:
                try:
                    job = create_publication_job(
                        content_item=candidate.content_item,
                        artifact=candidate.artifact,
                        destination=target.destination,
                        placement=target.placement,
                        visibility=target.visibility,
                    )
                except ValidationError:
                    continue
                created_jobs.append(job)
            if not created_jobs:
                continue
            for job in created_jobs:
                DailyContentPlanItem.objects.create(
                    plan=plan,
                    position=position,
                    slot_key=slot.key,
                    selection_group_key=selection_group,
                    publication_job=job,
                    scheduled_for=slot_times[slot.key],
                    rationale_code=reason,
                )
                position += 1
                attached_job_ids.add(job.pk)
            match_id = candidate.content_item.primary_match_id
            if (
                match_id is not None
                and candidate.content_item.content_type
                not in {ContentItem.ContentType.WEEKEND_RADAR, ContentItem.ContentType.ROUND_IN_60}
            ):
                used_match_ids.add(match_id)
            selection_count += 1
            if selection_count >= slot.maximum_selections:
                break

    return _load_result(plan)


@transaction.atomic
def finalize_daily_content_plan(plan, *, now=None):
    """Submit a DRAFT plan and its jobs for review without approving or scheduling."""

    if not isinstance(plan, DailyContentPlan) or plan.pk is None:
        raise ValidationError("A persisted DailyContentPlan is required.")
    now = _aware_now(now)
    locked = DailyContentPlan.objects.select_for_update().get(pk=plan.pk)
    if locked.status != DailyContentPlan.Status.DRAFT:
        raise ValidationError("Only a draft daily content plan may be finalized.")
    items = list(
        locked.items.select_related(
            "publication_job__render__content_item__primary_match",
            "publication_job__graphic_render__content_item__primary_match",
            "publication_job__carousel_render__content_item__primary_match",
        ).order_by("position", "id")
    )
    for item in items:
        job = item.publication_job
        if job.status not in {
            PublicationJob.Status.DRAFT,
            PublicationJob.Status.READY_FOR_REVIEW,
        }:
            raise ValidationError("Daily plan contains a job outside the review boundary.")
        if item.scheduled_for <= now:
            raise ValidationError(
                "Daily plan contains a publication time that is no longer future."
            )
        validate_daily_content_plan_time(
            item.content_item,
            scheduled_for=item.scheduled_for,
            planning_timezone=locked.timezone,
        )
        validate_pinned_publication_artifact(job)

    for item in items:
        if item.publication_job.status == PublicationJob.Status.DRAFT:
            submit_publication_job_for_review(item.publication_job)
    locked.status = DailyContentPlan.Status.READY_FOR_REVIEW
    locked.save(update_fields=["status", "updated_at"])
    return _load_result(locked)
