from __future__ import annotations

import hashlib
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from provider_data.adapters.registry import load_builtin_adapters
from provider_data.models import (
    CollectionTaskStatus,
    ProviderCollectionTask,
    ProviderRawSnapshot,
    ProviderRequestMetric,
    ProviderSnapshotCapability,
    ReservationStatus,
    SemanticStatus,
)
from provider_data.services.quota import QuotaManager
from provider_data.services.scheduler import AdaptiveCollectionScheduler
from provider_data.services.product_projection import ProductProjectionService
from provider_data.services.replay import RawReplayService
from provider_data.normalizers.registry import NORMALIZERS


class ProviderTaskExecutor:
    """Opt-in v2 execution path. No production schedule invokes it by default."""

    def __init__(self, *, registry=None, quota=None):
        self.registry = registry or load_builtin_adapters()
        self.quota = quota or QuotaManager()
        self.scheduler = AdaptiveCollectionScheduler(self.quota)

    def execute(self, task_id, *, worker_id, now=None):
        now = now or timezone.now()
        preview = ProviderCollectionTask.objects.select_related(
            "provider", "endpoint",
        ).get(pk=task_id)
        try:
            adapter = self.registry.create(preview.provider.slug)
            params = dict(preview.request_params or {})
            path_values = params.pop("path_values", {})
            request = adapter.prepare(
                preview.endpoint.key,
                path_values=path_values,
                params=params,
            )
        except Exception as exc:
            self._fail_before_claim(task_id, exc)
            raise

        task, reservation = self.scheduler.claim(
            task_id,
            worker_id=worker_id,
            now=now,
        )
        if hasattr(adapter, "authorize_quota"):
            adapter.authorize_quota(reservation)
        started = timezone.now()
        try:
            response = adapter.execute(request)
        except Exception as exc:
            latency = int((timezone.now() - started).total_seconds() * 1000)
            try:
                self._record_response_resilient(
                    reservation,
                    http_status=None,
                    semantic_status=SemanticStatus.ERROR,
                    latency_ms=max(0, latency),
                    error_code=type(exc).__name__,
                )
            finally:
                self._finish_after_failure(task, None, str(exc))
            raise

        latency = int((timezone.now() - started).total_seconds() * 1000)
        # Account for the sent request before RAW persistence. A storage error
        # must never make a provider-consumed request disappear from quota.
        try:
            reservation = self._record_response_resilient(
                reservation,
                http_status=response.status_code,
                semantic_status=response.semantic_status,
                latency_ms=max(0, latency),
                response_size_bytes=len(response.raw_body or b""),
                response_headers=dict(response.headers),
                error_code=response.error[:64],
            )
        except Exception as exc:
            self._finish_after_failure(task, None, f"response_accounting: {exc}")
            raise
        try:
            snapshot = self._persist_snapshot(task, request, response, reservation)
        except Exception as exc:
            # The HTTP request has already consumed provider quota.
            # Missing RAW requires operator review, not automatic refetch.
            self._finish_task(
                task,
                None,
                retry=False,
                blocked=True,
                error=f"raw_persistence_after_http: {exc}",
            )
            raise
        if response.semantic_status in {SemanticStatus.SUCCESS, SemanticStatus.PARTIAL}:
            try:
                self._postprocess(task, snapshot)
            except Exception as exc:
                # Transport already happened and RAW is durable. Retrying the
                # HTTP request would double-spend; preserve the receipt and
                # leave normalization/project recovery to replay.
                self._finish_task(
                    task,
                    snapshot,
                    retry=False,
                    blocked=True,
                    error=f"postprocess_after_raw: {type(exc).__name__}: {exc}",
                )
                raise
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
    def _postprocess(task, snapshot):
        key = (task.provider.slug, task.capability)
        if key not in NORMALIZERS:
            ProviderTaskExecutor._checkpoint(task.pk, {
                "normalization": "unsupported",
                "projection": "not_attempted",
            })
            return
        counts = RawReplayService().replay(
            provider_slug=task.provider.slug,
            capability=task.capability,
            after_id=snapshot.pk - 1,
            limit=1,
            commit=True,
        )
        if counts.errors:
            raise RuntimeError("normalization_error")
        projection_status = "not_available"
        projection_id = None
        if counts.accepted and task.match_id:
            candidate = ProductProjectionService().build(
                task.match_id,
                task.capability,
                cutoff=timezone.now(),
            )
            if candidate is not None:
                projection, _ = ProductProjectionService().persist(candidate)
                projection_status = "persisted"
                projection_id = projection.pk
        ProviderTaskExecutor._checkpoint(task.pk, {
            "normalization": (
                "accepted" if counts.accepted
                else ("identity_rejected" if counts.rejected else "empty")
            ),
            "normalization_version": NORMALIZERS[key][0],
            "projection": projection_status,
            "projection_id": projection_id,
        })

    @staticmethod
    @transaction.atomic
    def _checkpoint(task_id, values):
        task = ProviderCollectionTask.objects.select_for_update().get(pk=task_id)
        task.checkpoint = {**task.checkpoint, **values}
        task.save(update_fields=["checkpoint", "updated_at"])

    def _record_response_resilient(self, reservation, **values):
        try:
            return self.quota.record_response(reservation, **values)
        except Exception as primary_error:
            try:
                # A custom/injected manager may fail after transport. Use a
                # fresh manager so response accounting remains independent.
                return QuotaManager().record_response(reservation, **values)
            except Exception:
                # Last-resort minimal accounting intentionally stores no
                # response headers. It preserves the sent attempt and closes
                # the reservation even if quota header observation failed.
                with transaction.atomic():
                    locked = reservation.__class__.objects.select_for_update().get(
                        pk=reservation.pk,
                    )
                    status_map = {
                        SemanticStatus.SUCCESS: ReservationStatus.SUCCEEDED,
                        SemanticStatus.PARTIAL: ReservationStatus.SUCCEEDED,
                        SemanticStatus.EMPTY: ReservationStatus.EMPTY,
                        SemanticStatus.RATE_LIMITED: ReservationStatus.RATE_LIMITED,
                    }
                    locked.status = status_map.get(
                        values["semantic_status"], ReservationStatus.FAILED,
                    )
                    locked.completed_at = timezone.now()
                    locked.metadata = {
                        **locked.metadata,
                        "accounting_recovery": type(primary_error).__name__,
                    }
                    locked.save(update_fields=[
                        "status", "completed_at", "metadata",
                    ])
                    ProviderRequestMetric.objects.update_or_create(
                        reservation=locked,
                        defaults={
                            "http_status": values.get("http_status"),
                            "latency_ms": values.get("latency_ms"),
                            "semantic_status": values["semantic_status"],
                            "response_size_bytes": values.get("response_size_bytes"),
                            "error_code": (values.get("error_code") or "")[:64],
                            "response_headers": {},
                        },
                    )
                    return locked

    @staticmethod
    @transaction.atomic
    def _fail_before_claim(task_id, exc):
        task = ProviderCollectionTask.objects.select_for_update().select_related(
            "endpoint",
        ).get(pk=task_id)
        if task.status not in {CollectionTaskStatus.PENDING, CollectionTaskStatus.RETRY}:
            return
        task.attempts += 1
        max_attempts = int((task.endpoint.retry_policy or {}).get("max_attempts", 3))
        task.status = (
            CollectionTaskStatus.BLOCKED
            if task.attempts >= max_attempts
            else CollectionTaskStatus.RETRY
        )
        task.lease_owner = ""
        task.lease_until = None
        task.last_error = f"pre_transport: {type(exc).__name__}: {exc}"[:4000]
        task.due_at = timezone.now() + timedelta(minutes=1)
        task.save(update_fields=[
            "status", "attempts", "lease_owner", "lease_until", "last_error",
            "due_at", "updated_at",
        ])

    def _finish_after_failure(self, task, snapshot, error):
        max_attempts = int((task.endpoint.retry_policy or {}).get("max_attempts", 3))
        self._finish_task(
            task,
            snapshot,
            retry=task.attempts < max_attempts,
            blocked=task.attempts >= max_attempts,
            error=error,
        )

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
            payload_size_bytes=len(response.raw_body or b""),
            content_sha256=hashlib.sha256(response.raw_body or b"").hexdigest(),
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
    @transaction.atomic
    def _finish_task(task, snapshot, *, retry, error, blocked=False):
        task = ProviderCollectionTask.objects.select_for_update().get(pk=task.pk)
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
