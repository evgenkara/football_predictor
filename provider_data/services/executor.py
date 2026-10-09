from __future__ import annotations

import hashlib
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from provider_data.adapters.registry import load_builtin_adapters
from provider_data.models import (
    CollectionTaskStatus,
    ProviderRawSnapshot,
    ProviderSnapshotCapability,
    ReservationStatus,
    SemanticStatus,
)
from provider_data.services.quota import QuotaManager
from provider_data.services.scheduler import AdaptiveCollectionScheduler


class ProviderTaskExecutor:
    """Opt-in v2 execution path. No production schedule invokes it by default."""

    def __init__(self, *, registry=None, quota=None):
        self.registry = registry or load_builtin_adapters()
        self.quota = quota or QuotaManager()
        self.scheduler = AdaptiveCollectionScheduler(self.quota)

    def execute(self, task_id, *, worker_id, now=None):
        now = now or timezone.now()
        task, reservation = self.scheduler.claim(
            task_id,
            worker_id=worker_id,
            now=now,
        )
        adapter = self.registry.create(task.provider.slug)
        params = dict(task.request_params or {})
        path_values = params.pop("path_values", {})
        request = adapter.prepare(
            task.endpoint.key,
            path_values=path_values,
            params=params,
        )
        started = timezone.now()
        try:
            response = adapter.execute(request)
        except Exception as exc:
            latency = int((timezone.now() - started).total_seconds() * 1000)
            self.quota.record_response(
                reservation,
                http_status=None,
                semantic_status=SemanticStatus.ERROR,
                latency_ms=max(0, latency),
                error_code=type(exc).__name__,
            )
            self._finish_task(task, None, retry=True, error=str(exc))
            raise

        latency = int((timezone.now() - started).total_seconds() * 1000)
        snapshot = self._persist_snapshot(task, request, response, reservation)
        reservation = self.quota.record_response(
            reservation,
            http_status=response.status_code,
            semantic_status=response.semantic_status,
            latency_ms=max(0, latency),
            response_size_bytes=len(response.raw_body),
            response_headers=dict(response.headers),
            error_code=response.error[:64],
        )
        retry = response.semantic_status in {
            SemanticStatus.ERROR,
            SemanticStatus.RATE_LIMITED,
        }
        max_attempts = int((task.endpoint.retry_policy or {}).get("max_attempts", 3))
        blocked = retry and task.attempts >= max_attempts
        self._finish_task(
            task, snapshot, retry=retry and not blocked,
            blocked=blocked, error=response.error,
        )
        return task, reservation, snapshot

    @staticmethod
    @transaction.atomic
    def _persist_snapshot(task, request, response, reservation):
        phase = {
            "live": "live",
            "prematch": "prematch",
            "historical": "postmatch",
        }[task.lane]
        identity = task.checkpoint.get("identity", {})
        snapshot = ProviderRawSnapshot.objects.create(
            provider=task.provider,
            capability=task.capability,
            phase=phase,
            endpoint=request.path,
            request_key=task.dedupe_key,
            request_params=dict(request.params),
            external_match_id=str(identity.get("external_match_id") or ""),
            external_team_id=str(identity.get("external_team_id") or ""),
            external_tournament_id=str(identity.get("external_tournament_id") or ""),
            external_player_id=str(identity.get("external_player_id") or ""),
            http_status=response.status_code,
            semantic_status=response.semantic_status,
            payload=response.payload,
            payload_size_bytes=len(response.raw_body),
            content_sha256=hashlib.sha256(response.raw_body).hexdigest(),
            response_headers=dict(response.headers),
            collector_version="provider_pipeline_v2",
            schema_version="raw_v2",
            metadata={"reservation_id": reservation.pk, "task_id": task.pk},
        )
        ProviderSnapshotCapability.objects.create(
            snapshot=snapshot,
            capability=task.capability,
            semantic_status=response.semantic_status,
            item_count=(len(response.payload) if isinstance(response.payload, list) else None),
            metadata={"primary": True},
        )
        return snapshot

    @staticmethod
    def _finish_task(task, snapshot, *, retry, error, blocked=False):
        task.status = (
            CollectionTaskStatus.BLOCKED
            if blocked
            else (CollectionTaskStatus.RETRY if retry else CollectionTaskStatus.COMPLETE)
        )
        task.lease_owner = ""
        task.lease_until = None
        task.last_error = (error or "")[:4000]
        if snapshot is not None:
            task.checkpoint = {**task.checkpoint, "snapshot_id": snapshot.pk}
        if retry:
            task.due_at = timezone.now() + timedelta(minutes=1)
        task.save(update_fields=[
            "status", "lease_owner", "lease_until", "last_error",
            "checkpoint", "due_at", "updated_at",
        ])
