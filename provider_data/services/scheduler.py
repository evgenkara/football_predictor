from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from provider_data.models import (
    CollectionLane,
    CollectionTaskStatus,
    ProviderCollectionTask,
)
from provider_data.services.quota import QuotaDenied, QuotaManager


LANE_RANK = {
    CollectionLane.LIVE: 0,
    CollectionLane.PREMATCH: 1,
    CollectionLane.HISTORICAL: 4,
}

COORDINATED_PROVIDER_SLUGS = (
    "api_football", "bsd_football", "goal_api", "highlightly",
)


@dataclass(frozen=True)
class PlannedTask:
    task_id: int
    provider: str
    endpoint: str
    capability: str
    lane: str
    score: tuple
    allowed: bool
    reason: str
    remaining_units: int | None
    reset_at: object | None


class AdaptiveCollectionScheduler:
    """Provider-neutral queue planner. It never imports provider collectors."""

    def __init__(self, quota_manager=None):
        self.quota = quota_manager or QuotaManager()

    @staticmethod
    def score(task, now):
        freshness = task.freshness_deadline or task.due_at
        overdue_seconds = max(0, int((now - freshness).total_seconds()))
        value_per_unit = float(task.expected_gain) / max(1, task.endpoint.quota_cost)
        # Lower tuples win. Live criticality, explicit priority and staleness
        # precede expected incremental coverage per unit.
        return (
            LANE_RANK[task.lane],
            int(task.base_priority),
            -overdue_seconds,
            -value_per_unit,
            task.due_at,
            task.pk,
        )

    def candidates(self, *, now=None, task_ids=None):
        now = now or timezone.now()
        queryset = (
            ProviderCollectionTask.objects.filter(
                status__in=[CollectionTaskStatus.PENDING, CollectionTaskStatus.RETRY],
                due_at__lte=now,
                provider__is_enabled=True,
                endpoint__is_enabled=True,
            )
            .filter(Q(lease_until__isnull=True) | Q(lease_until__lt=now))
            .filter(
                Q(endpoint__metadata__implementation_status__isnull=True)
                | ~Q(endpoint__metadata__implementation_status="unsupported")
            )
            .filter(
                ~Q(provider__slug__in=COORDINATED_PROVIDER_SLUGS)
                | Q(endpoint__metadata__collection_owner="v2")
            )
            .select_related("provider", "endpoint", "match")
        )
        if task_ids is not None:
            queryset = queryset.filter(pk__in=task_ids)
        return queryset

    def plan(self, *, limit=100, now=None, task_ids=None):
        now = now or timezone.now()
        tasks = sorted(
            self.candidates(now=now, task_ids=task_ids),
            key=lambda row: self.score(row, now),
        )
        result = []
        for task in tasks[:limit]:
            decision = self.quota.inspect(
                task.endpoint,
                lane=task.lane,
                is_critical=(task.lane == CollectionLane.LIVE),
                now=now,
            )
            result.append(PlannedTask(
                task_id=task.pk,
                provider=task.provider.slug,
                endpoint=task.endpoint.key,
                capability=task.capability,
                lane=task.lane,
                score=self.score(task, now),
                allowed=decision.allowed,
                reason=decision.reason,
                remaining_units=decision.remaining_units,
                reset_at=decision.reset_at,
            ))
        return result

    @transaction.atomic
    def claim(self, task_id, *, worker_id, lease_seconds=300, now=None):
        now = now or timezone.now()
        task = (
            ProviderCollectionTask.objects.select_for_update()
            .select_related("provider", "endpoint")
            .get(pk=task_id)
        )
        if task.status not in {CollectionTaskStatus.PENDING, CollectionTaskStatus.RETRY}:
            raise ValueError("task_not_claimable")
        if (
            not task.provider.is_enabled
            or not task.endpoint.is_enabled
            or task.endpoint.metadata.get("implementation_status") == "unsupported"
            or (
                task.provider.slug in COORDINATED_PROVIDER_SLUGS
                and task.endpoint.metadata.get("collection_owner") != "v2"
            )
        ):
            raise ValueError("endpoint_not_operational")
        if task.due_at > now or (task.lease_until and task.lease_until >= now):
            raise ValueError("task_not_due")
        attempt = task.attempts + 1
        reservation = self.quota.reserve(
            task.endpoint,
            lane=task.lane,
            idempotency_key=task.dedupe_key,
            attempt=attempt,
            is_critical=(task.lane == CollectionLane.LIVE),
            metadata={"task_id": task.pk, "worker_id": worker_id},
            now=now,
        ).reservation
        task.status = CollectionTaskStatus.LEASED
        task.attempts = attempt
        task.lease_owner = worker_id
        task.lease_until = now + timedelta(seconds=lease_seconds)
        task.checkpoint = {**task.checkpoint, "reservation_id": reservation.pk}
        task.save(update_fields=[
            "status", "attempts", "lease_owner", "lease_until",
            "checkpoint", "updated_at",
        ])
        return task, reservation
