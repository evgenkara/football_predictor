"""Durable, provider-neutral publication queue execution services."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db import connection, transaction
from django.db.models import Case, DateTimeField, F, Q, When
from django.utils import timezone

from content_engine.delivery.errors import (
    AdapterConfigurationError,
    AdapterError,
    AdapterTransientError,
    AdapterUncertainError,
    PublicationClaimError,
    PublicationClaimOwnershipError,
)
from content_engine.delivery.models import AdapterDeliveryResult
from content_engine.delivery.registry import PlatformAdapterRegistry
from content_engine.delivery.services import prepare_claimed_publication_delivery
from content_engine.models import DeliveryAttempt, PublicationJob


DEFAULT_BATCH_SIZE = 20
MAX_BATCH_SIZE = 100
DELIVERY_LEASE_DURATION = timedelta(minutes=15)
MAX_ERROR_MESSAGE_LENGTH = 2_000


@dataclass(frozen=True)
class DeliveryRetryPolicy:
    """Code-governed V1 retry ceiling and deterministic backoff schedule."""

    max_attempts: int = 5
    backoff_delays: tuple[timedelta, ...] = (
        timedelta(minutes=5),
        timedelta(minutes=15),
        timedelta(minutes=45),
        timedelta(hours=2),
    )

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("Retry policy must allow at least one attempt.")
        if len(self.backoff_delays) != self.max_attempts - 1:
            raise ValueError("Retry policy needs one delay before every retry attempt.")
        if any(delay <= timedelta(0) for delay in self.backoff_delays):
            raise ValueError("Retry delays must be positive.")

    def retry_at(self, *, failed_attempt: int, now: datetime) -> datetime:
        if failed_attempt < 1 or failed_attempt >= self.max_attempts:
            raise ValueError("No retry delay exists for this attempt number.")
        return now + self.backoff_delays[failed_attempt - 1]


DELIVERY_RETRY_POLICY = DeliveryRetryPolicy()


@dataclass(frozen=True)
class ClaimedDelivery:
    publication_job_id: int
    delivery_attempt_id: int
    attempt_number: int
    claim_token: uuid.UUID
    destination: str
    idempotency_key: str
    lease_until: datetime


@dataclass(frozen=True)
class PublicationProcessingResult:
    publication_job_id: int
    outcome: str
    delivery_attempt_id: int | None = None

    @property
    def claimed(self) -> bool:
        return self.delivery_attempt_id is not None


@dataclass(frozen=True)
class WorkerBatchResult:
    examined: int
    claimed: int
    published: int
    retry_scheduled: int
    failed: int
    skipped: int
    attempt_ids: tuple[int, ...]


@dataclass(frozen=True)
class StaleClaimRecoveryResult:
    examined: int
    recovered: int
    attempt_ids: tuple[int, ...]


def _validated_now(value: datetime | None) -> datetime:
    moment = value or timezone.now()
    if not isinstance(moment, datetime) or timezone.is_naive(moment):
        raise ValidationError("Publication worker timestamps must be timezone-aware.")
    return moment


def _validated_limit(limit: int) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValidationError("Publication worker limit must be a positive integer.")
    if limit > MAX_BATCH_SIZE:
        raise ValidationError(
            f"Publication worker limit cannot exceed {MAX_BATCH_SIZE}."
        )
    return limit


def _due_condition(now: datetime) -> Q:
    return Q(
        status=PublicationJob.Status.SCHEDULED,
        scheduled_for__lte=now,
    ) | Q(
        status=PublicationJob.Status.RETRY_WAIT,
        next_attempt_at__lte=now,
    )


def find_due_publications(
    *, now: datetime | None = None, limit: int = DEFAULT_BATCH_SIZE
) -> tuple[PublicationJob, ...]:
    """Return one bounded, deterministic snapshot of due publication jobs."""

    moment = _validated_now(now)
    batch_limit = _validated_limit(limit)
    queryset = (
        PublicationJob.objects.filter(_due_condition(moment))
        .annotate(
            effective_due_at=Case(
                When(
                    status=PublicationJob.Status.SCHEDULED,
                    then=F("scheduled_for"),
                ),
                When(
                    status=PublicationJob.Status.RETRY_WAIT,
                    then=F("next_attempt_at"),
                ),
                output_field=DateTimeField(),
            )
        )
        .order_by("effective_due_at", "id")[:batch_limit]
    )
    return tuple(queryset)


def _locking_queryset():
    queryset = PublicationJob.objects
    if connection.features.has_select_for_update_skip_locked:
        return queryset.select_for_update(skip_locked=True)
    return queryset.select_for_update()


def _is_due(job: PublicationJob, now: datetime) -> bool:
    if job.status == PublicationJob.Status.SCHEDULED:
        return job.scheduled_for is not None and job.scheduled_for <= now
    if job.status == PublicationJob.Status.RETRY_WAIT:
        return job.next_attempt_at is not None and job.next_attempt_at <= now
    return False


@transaction.atomic
def claim_due_publication(
    job_id: int, *, now: datetime | None = None
) -> ClaimedDelivery:
    """Atomically claim one due job and create its STARTED attempt."""

    moment = _validated_now(now)
    job = _locking_queryset().filter(pk=job_id).first()
    if job is None:
        raise PublicationClaimError("Publication job does not exist or is locked.")
    if not _is_due(job, moment):
        raise PublicationClaimError("Publication job is not due and claimable.")
    if job.attempt_count >= DELIVERY_RETRY_POLICY.max_attempts:
        raise PublicationClaimError("Publication job has exhausted its attempt policy.")

    claim_token = uuid.uuid4()
    lease_until = moment + DELIVERY_LEASE_DURATION
    attempt_number = job.attempt_count + 1
    job.status = PublicationJob.Status.PUBLISHING
    job.attempt_count = attempt_number
    job.next_attempt_at = None
    job.delivery_claim_token = claim_token
    job.delivery_claimed_at = moment
    job.delivery_lease_until = lease_until
    job.save(
        update_fields=[
            "status",
            "attempt_count",
            "next_attempt_at",
            "delivery_claim_token",
            "delivery_claimed_at",
            "delivery_lease_until",
            "updated_at",
        ]
    )
    attempt = DeliveryAttempt(
        publication_job=job,
        attempt_number=attempt_number,
        idempotency_key=job.publication_key,
        destination=job.destination,
        started_at=moment,
    )
    attempt.save()
    return ClaimedDelivery(
        publication_job_id=job.pk,
        delivery_attempt_id=attempt.pk,
        attempt_number=attempt_number,
        claim_token=claim_token,
        destination=job.destination,
        idempotency_key=job.publication_key,
        lease_until=lease_until,
    )


def _locked_owned_claim(claimed: ClaimedDelivery):
    job = PublicationJob.objects.select_for_update().filter(
        pk=claimed.publication_job_id
    ).first()
    attempt = DeliveryAttempt.objects.select_for_update().filter(
        pk=claimed.delivery_attempt_id
    ).first()
    if (
        job is None
        or attempt is None
        or job.status != PublicationJob.Status.PUBLISHING
        or job.delivery_claim_token != claimed.claim_token
        or attempt.publication_job_id != job.pk
        or attempt.status != DeliveryAttempt.Status.STARTED
        or attempt.attempt_number != job.attempt_count
        or attempt.attempt_number != claimed.attempt_number
        or attempt.idempotency_key != job.publication_key
        or attempt.idempotency_key != claimed.idempotency_key
        or attempt.destination != job.destination
        or attempt.destination != claimed.destination
    ):
        raise PublicationClaimOwnershipError(
            "Delivery finalization does not own the active publication claim."
        )
    return job, attempt


def _validate_success_result(
    claimed: ClaimedDelivery, result: AdapterDeliveryResult
) -> None:
    if not isinstance(result, AdapterDeliveryResult):
        raise AdapterConfigurationError(
            "Platform adapters must return an AdapterDeliveryResult."
        )
    if not result.success:
        raise AdapterConfigurationError(
            "Platform adapters must raise a typed error instead of returning failure."
        )
    if result.retryable:
        raise AdapterConfigurationError("A successful adapter result cannot be retryable.")
    if result.destination != claimed.destination:
        raise AdapterConfigurationError(
            "Adapter result destination does not match the claimed publication."
        )
    if not result.external_publication_id and not result.external_url:
        raise AdapterConfigurationError(
            "A successful adapter result requires a stable external identity."
        )
    if result.external_publication_id and len(result.external_publication_id) > 255:
        raise AdapterConfigurationError("Adapter external publication ID is too long.")
    if result.external_url:
        if len(result.external_url) > 500:
            raise AdapterConfigurationError("Adapter external URL is too long.")
        try:
            URLValidator()(result.external_url)
        except ValidationError as exc:
            raise AdapterConfigurationError("Adapter external URL is invalid.") from exc
    if len(result.provider_status) > 255:
        raise AdapterConfigurationError("Adapter provider status is too long.")


@transaction.atomic
def finalize_publication_success(
    claimed: ClaimedDelivery,
    result: AdapterDeliveryResult,
    *,
    now: datetime | None = None,
) -> PublicationProcessingResult:
    """Persist success only for the exact active claim and STARTED attempt."""

    moment = _validated_now(now)
    _validate_success_result(claimed, result)
    job, attempt = _locked_owned_claim(claimed)

    attempt.status = DeliveryAttempt.Status.SUCCEEDED
    attempt.finished_at = moment
    attempt.provider_status = result.provider_status
    attempt.external_publication_id = result.external_publication_id or ""
    attempt.external_url = result.external_url or ""
    attempt.save()

    job.status = PublicationJob.Status.PUBLISHED
    job.published_at = moment
    job.external_post_id = result.external_publication_id or ""
    job.external_url = result.external_url or ""
    job.last_error = ""
    job.next_attempt_at = None
    job.delivery_claim_token = None
    job.delivery_claimed_at = None
    job.delivery_lease_until = None
    job.save(
        update_fields=[
            "status",
            "published_at",
            "external_post_id",
            "external_url",
            "last_error",
            "next_attempt_at",
            "delivery_claim_token",
            "delivery_claimed_at",
            "delivery_lease_until",
            "updated_at",
        ]
    )
    return PublicationProcessingResult(
        publication_job_id=job.pk,
        outcome="published",
        delivery_attempt_id=attempt.pk,
    )


_SENSITIVE_VALUE = re.compile(
    r"(?i)(authorization|bearer|api[_ -]?key|token|password|secret)"
    r"(\s*[:=]\s*|\s+)[^\s,;]+"
)


def _safe_error_message(error: Exception) -> str:
    raw = str(error).replace("\x00", " ").replace("\r", " ")
    redacted = _SENSITIVE_VALUE.sub(lambda match: f"{match.group(1)}=[redacted]", raw)
    concise = " ".join(redacted.split())
    class_name = type(error).__name__
    message = f"{class_name}: {concise}" if concise else class_name
    return message[:MAX_ERROR_MESSAGE_LENGTH]


def _failure_classification(error: Exception) -> str:
    if isinstance(error, AdapterError):
        return error.classification
    if isinstance(error, ValidationError):
        return "artifact_validation"
    return "internal_failure"


@transaction.atomic
def finalize_publication_failure(
    claimed: ClaimedDelivery,
    error: Exception,
    *,
    now: datetime | None = None,
) -> PublicationProcessingResult:
    """Persist a typed retry or terminal failure for the exact active claim."""

    moment = _validated_now(now)
    job, attempt = _locked_owned_claim(claimed)
    message = _safe_error_message(error)
    is_retryable = isinstance(error, AdapterTransientError)
    has_attempts_remaining = attempt.attempt_number < DELIVERY_RETRY_POLICY.max_attempts

    if is_retryable and has_attempts_remaining:
        classification = error.classification
        next_retry_at = DELIVERY_RETRY_POLICY.retry_at(
            failed_attempt=attempt.attempt_number,
            now=moment,
        )
        attempt.status = DeliveryAttempt.Status.RETRYABLE_FAILURE
        attempt.retryable = True
        attempt.next_retry_at = next_retry_at
        job.status = PublicationJob.Status.RETRY_WAIT
        job.next_attempt_at = next_retry_at
        outcome = "retry_scheduled"
    else:
        classification = (
            "retry_exhausted" if is_retryable else _failure_classification(error)
        )
        attempt.status = (
            DeliveryAttempt.Status.UNCERTAIN
            if isinstance(error, AdapterUncertainError)
            else DeliveryAttempt.Status.PERMANENT_FAILURE
        )
        attempt.retryable = False
        attempt.next_retry_at = None
        job.status = PublicationJob.Status.FAILED
        job.next_attempt_at = None
        outcome = "failed"

    attempt.finished_at = moment
    attempt.error_classification = classification
    attempt.error_message = message
    attempt.save()

    job.last_error = f"{classification}: {message}"[:MAX_ERROR_MESSAGE_LENGTH]
    job.delivery_claim_token = None
    job.delivery_claimed_at = None
    job.delivery_lease_until = None
    job.save(
        update_fields=[
            "status",
            "next_attempt_at",
            "last_error",
            "delivery_claim_token",
            "delivery_claimed_at",
            "delivery_lease_until",
            "updated_at",
        ]
    )
    return PublicationProcessingResult(
        publication_job_id=job.pk,
        outcome=outcome,
        delivery_attempt_id=attempt.pk,
    )


def _validate_registry(registry: PlatformAdapterRegistry) -> None:
    if not isinstance(registry, PlatformAdapterRegistry):
        raise AdapterConfigurationError(
            "Publication workers require an explicit PlatformAdapterRegistry."
        )
    if not registry.registered_destinations:
        raise AdapterConfigurationError(
            "Publication worker registry has no configured live adapters; no jobs claimed."
        )


def _prepare_owned_delivery(
    claimed: ClaimedDelivery, registry: PlatformAdapterRegistry
):
    job = PublicationJob.objects.filter(pk=claimed.publication_job_id).first()
    if (
        job is None
        or job.status != PublicationJob.Status.PUBLISHING
        or job.delivery_claim_token != claimed.claim_token
    ):
        raise PublicationClaimOwnershipError(
            "Delivery invocation does not own the active publication claim."
        )
    return prepare_claimed_publication_delivery(job, registry)


def process_publication_job(
    job_id: int,
    registry: PlatformAdapterRegistry,
    *,
    now: datetime | None = None,
) -> PublicationProcessingResult:
    """Claim and safely execute one due publication job."""

    _validate_registry(registry)
    moment = _validated_now(now)
    try:
        claimed = claim_due_publication(job_id, now=moment)
    except PublicationClaimError:
        return PublicationProcessingResult(job_id, "skipped")

    try:
        prepared = _prepare_owned_delivery(claimed, registry)
        result = prepared.adapter.publish(prepared.package)
        _validate_success_result(claimed, result)
    except PublicationClaimOwnershipError:
        return PublicationProcessingResult(
            job_id, "skipped", claimed.delivery_attempt_id
        )
    except Exception as error:
        try:
            return finalize_publication_failure(claimed, error, now=moment)
        except PublicationClaimOwnershipError:
            return PublicationProcessingResult(
                job_id, "skipped", claimed.delivery_attempt_id
            )

    try:
        return finalize_publication_success(claimed, result, now=moment)
    except PublicationClaimOwnershipError:
        return PublicationProcessingResult(job_id, "skipped", claimed.delivery_attempt_id)


def process_due_publications(
    registry: PlatformAdapterRegistry,
    *,
    now: datetime | None = None,
    limit: int = DEFAULT_BATCH_SIZE,
) -> WorkerBatchResult:
    """Process one bounded due snapshot while isolating independent job failures."""

    _validate_registry(registry)
    moment = _validated_now(now)
    due_jobs = find_due_publications(now=moment, limit=limit)
    results = tuple(
        process_publication_job(job.pk, registry, now=moment) for job in due_jobs
    )
    attempt_ids = tuple(
        result.delivery_attempt_id
        for result in results
        if result.delivery_attempt_id is not None
    )
    return WorkerBatchResult(
        examined=len(due_jobs),
        claimed=sum(result.claimed for result in results),
        published=sum(result.outcome == "published" for result in results),
        retry_scheduled=sum(
            result.outcome == "retry_scheduled" for result in results
        ),
        failed=sum(result.outcome == "failed" for result in results),
        skipped=sum(result.outcome == "skipped" for result in results),
        attempt_ids=attempt_ids,
    )


def _recover_one_stale_claim(
    job_id: int, *, now: datetime
) -> tuple[bool, int | None]:
    with transaction.atomic():
        job = _locking_queryset().filter(
            pk=job_id,
            status=PublicationJob.Status.PUBLISHING,
            delivery_lease_until__lte=now,
        ).first()
        if job is None:
            return False, None
        attempt = DeliveryAttempt.objects.select_for_update().filter(
            publication_job=job,
            attempt_number=job.attempt_count,
            status=DeliveryAttempt.Status.STARTED,
        ).first()
        if attempt is not None:
            attempt.status = DeliveryAttempt.Status.UNCERTAIN
            attempt.finished_at = now
            attempt.error_classification = "uncertain_delivery"
            attempt.error_message = (
                "Worker lease expired; remote publication outcome is unknown."
            )
            attempt.save()

        job.status = PublicationJob.Status.FAILED
        job.next_attempt_at = None
        job.last_error = (
            "uncertain_delivery: worker lease expired; remote outcome may be unknown"
        )
        job.delivery_claim_token = None
        job.delivery_claimed_at = None
        job.delivery_lease_until = None
        job.save(
            update_fields=[
                "status",
                "next_attempt_at",
                "last_error",
                "delivery_claim_token",
                "delivery_claimed_at",
                "delivery_lease_until",
                "updated_at",
            ]
        )
        return True, attempt.pk if attempt is not None else None


def recover_stale_publication_claims(
    *, now: datetime | None = None, limit: int = MAX_BATCH_SIZE
) -> StaleClaimRecoveryResult:
    """Conservatively terminalize expired claims without invoking any adapter."""

    moment = _validated_now(now)
    batch_limit = _validated_limit(limit)
    job_ids = tuple(
        PublicationJob.objects.filter(
            status=PublicationJob.Status.PUBLISHING,
            delivery_lease_until__lte=moment,
        )
        .order_by("delivery_lease_until", "id")
        .values_list("id", flat=True)[:batch_limit]
    )
    recoveries = tuple(
        _recover_one_stale_claim(job_id, now=moment) for job_id in job_ids
    )
    attempt_ids = tuple(
        attempt_id
        for recovered, attempt_id in recoveries
        if recovered and attempt_id is not None
    )
    return StaleClaimRecoveryResult(
        examined=len(job_ids),
        recovered=sum(recovered for recovered, _ in recoveries),
        attempt_ids=attempt_ids,
    )
