from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone as dt_timezone
from typing import Any

from django.utils import timezone
from django.utils.dateparse import parse_datetime

from provider_data.models import (
    CollectionLane,
    Provider,
    ProviderEndpoint,
    ProviderQuotaPolicy,
    ProviderRequestReservation,
    QuotaWindowKind,
    SemanticStatus,
)
from provider_data.services.quota import QuotaDenied, QuotaManager, ReservationResult
from provider_data.services.quota_runtime import assert_shared_quota_database


GOAL_PROVIDER_SLUG = "goal_api"
GOAL_DAILY_LIMIT = 1000
GOAL_SAFETY_RESERVE = 1
GOAL_POLICY_NAME = "goal-free-calendar-day-utc"


class GoalQuotaDuplicate(RuntimeError):
    """The identical request was already sent in this UTC quota window."""

    def __init__(self, reservation: ProviderRequestReservation):
        self.reservation = reservation
        super().__init__("goal_request_already_accounted")


@dataclass(frozen=True)
class GoalQuotaReceipt:
    reservation: ProviderRequestReservation
    window_key: str


def utc_day_start(now: datetime) -> datetime:
    return now.astimezone(dt_timezone.utc).replace(
        hour=0, minute=0, second=0, microsecond=0,
    )


def next_utc_day(now: datetime) -> datetime:
    return utc_day_start(now) + timedelta(days=1)


def request_fingerprint(path: str, params: dict[str, Any] | None = None) -> str:
    normalized_path = "/" + path.lstrip("/")
    normalized_params = sorted(
        (str(key), value)
        for key, value in (params or {}).items()
        if value is not None
    )
    raw = json.dumps(
        [normalized_path, normalized_params],
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def endpoint_key_for_path(path: str) -> str:
    clean = "/" + path.lstrip("/")
    if clean.endswith("/statistics"):
        return "statistics"
    if clean.endswith("/lineups"):
        return "lineups"
    if clean.endswith(("/events", "/substitutions", "/cards")):
        return "events"
    if clean.startswith("/standings"):
        return "standings"
    if clean.startswith("/odds"):
        return "odds"
    return "fixtures"


def semantic_for_response(response) -> str:
    if response.status_code == 429:
        return SemanticStatus.RATE_LIMITED
    if response.status_code in (401, 403):
        return SemanticStatus.FORBIDDEN
    if not 200 <= response.status_code < 300:
        return SemanticStatus.ERROR
    if not isinstance(response.payload, dict):
        return SemanticStatus.ERROR
    if response.payload.get("success") is not True:
        return SemanticStatus.ERROR
    data = response.payload.get("data")
    if data in (None, [], {}):
        return SemanticStatus.EMPTY
    return SemanticStatus.SUCCESS


def configure_goal_quota(
    provider: Provider,
    *,
    now: datetime | None = None,
) -> ProviderQuotaPolicy:
    """Install the confirmed free-plan boundary without trusting a partial day."""
    if provider.slug != GOAL_PROVIDER_SLUG:
        raise ValueError("configure_goal_quota requires goal_api provider")
    now = now or timezone.now()
    existing = ProviderQuotaPolicy.objects.filter(
        provider=provider,
        endpoint__isnull=True,
        name=GOAL_POLICY_NAME,
        lane="",
    ).first()
    metadata = dict(existing.metadata if existing else {})
    metadata.setdefault("ledger_complete_from_utc", next_utc_day(now).isoformat())
    metadata.update({
        "confirmed_limit": GOAL_DAILY_LIMIT,
        "confirmed_reset": "00:00 UTC",
        "accounting": "all_transport_attempts",
    })
    policy, _ = ProviderQuotaPolicy.objects.update_or_create(
        provider=provider,
        endpoint=None,
        name=GOAL_POLICY_NAME,
        lane="",
        defaults={
            "window_kind": QuotaWindowKind.CALENDAR_DAY,
            "limit_units": GOAL_DAILY_LIMIT,
            "is_unlimited": False,
            "window_seconds": None,
            "timezone_name": "UTC",
            "reserve_units": GOAL_SAFETY_RESERVE,
            "trust_headers": True,
            "header_mapping": {
                "limit": "x-ratelimit-limit",
                "remaining": "x-ratelimit-remaining",
                "reset": "x-ratelimit-reset",
            },
            "is_enabled": True,
            "metadata": metadata,
        },
    )
    return policy


class GoalQuotaCoordinator:
    """Shared GOAL arbitration used by legacy and research transports."""

    def __init__(self, provider: Provider, *, manager: QuotaManager | None = None):
        if provider.slug != GOAL_PROVIDER_SLUG:
            raise ValueError("GoalQuotaCoordinator requires goal_api provider")
        self.provider = provider
        self.manager = manager or QuotaManager()
        assert_shared_quota_database()

    def _policy(self) -> ProviderQuotaPolicy:
        policy = ProviderQuotaPolicy.objects.filter(
            provider=self.provider,
            endpoint__isnull=True,
            name=GOAL_POLICY_NAME,
            lane="",
            is_enabled=True,
        ).first()
        if policy is None:
            raise QuotaDenied("goal_quota_policy_missing")
        if (
            policy.limit_units != GOAL_DAILY_LIMIT
            or policy.timezone_name != "UTC"
            or policy.window_kind != QuotaWindowKind.CALENDAR_DAY
        ):
            raise QuotaDenied("goal_quota_policy_invalid", policy=policy)
        return policy

    def _assert_ledger_known(self, now: datetime) -> ProviderQuotaPolicy:
        policy = self._policy()
        value = (policy.metadata or {}).get("ledger_complete_from_utc")
        cutoff = parse_datetime(str(value or ""))
        if cutoff is None:
            raise QuotaDenied("goal_quota_remaining_unknown", policy=policy)
        if timezone.is_naive(cutoff):
            cutoff = timezone.make_aware(cutoff, dt_timezone.utc)
        if utc_day_start(now) < cutoff.astimezone(dt_timezone.utc):
            raise QuotaDenied(
                "goal_quota_remaining_unknown",
                policy=policy,
                reset_at=cutoff,
            )
        return policy

    def endpoint(self, path: str) -> ProviderEndpoint:
        key = endpoint_key_for_path(path)
        try:
            return ProviderEndpoint.objects.get(
                provider=self.provider,
                key=key,
                is_enabled=True,
            )
        except ProviderEndpoint.DoesNotExist as exc:
            raise QuotaDenied(f"goal_endpoint_missing:{key}") from exc

    def inspect(self, path: str, *, lane: str, now: datetime | None = None):
        now = now or timezone.now()
        self._assert_ledger_known(now)
        return self.manager.inspect(self.endpoint(path), lane=lane, now=now)

    def reserve(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        lane: str = CollectionLane.HISTORICAL,
        source: str,
        metadata: dict[str, Any] | None = None,
        now: datetime | None = None,
        is_critical: bool = False,
        require_complete_ledger: bool = True,
    ) -> GoalQuotaReceipt:
        now = now or timezone.now()
        if require_complete_ledger:
            self._assert_ledger_known(now)
        else:
            self._policy()
        day = utc_day_start(now).date().isoformat()
        fingerprint = request_fingerprint(path, params)
        idempotency_key = f"goal:{day}:{fingerprint}"
        result: ReservationResult = self.manager.reserve(
            self.endpoint(path),
            lane=lane,
            idempotency_key=idempotency_key,
            is_critical=is_critical,
            metadata={
                "collector": source,
                "request_fingerprint": fingerprint,
                **(metadata or {}),
            },
            now=now,
        )
        if not result.created:
            raise GoalQuotaDuplicate(result.reservation)
        return GoalQuotaReceipt(result.reservation, day)

    def record_response(self, receipt: GoalQuotaReceipt, response):
        return self.manager.record_response(
            receipt.reservation,
            http_status=response.status_code,
            semantic_status=semantic_for_response(response),
            response_size_bytes=len(response.raw_body or b""),
            response_headers=response.headers,
        )

    def record_uncertain(self, receipt: GoalQuotaReceipt, error: BaseException):
        return self.manager.record_response(
            receipt.reservation,
            http_status=None,
            semantic_status=SemanticStatus.ERROR,
            error_code=type(error).__name__[:64],
        )

    def get(
        self,
        client,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        lane: str = CollectionLane.HISTORICAL,
        source: str,
        metadata: dict[str, Any] | None = None,
    ):
        receipt = self.reserve(
            path,
            params=params,
            lane=lane,
            source=source,
            metadata=metadata,
        )
        try:
            response = client.get(
                path,
                params=params,
                quota_reservation_id=receipt.reservation.pk,
            )
        except BaseException as exc:
            self.record_uncertain(receipt, exc)
            raise
        self.record_response(receipt, response)
        return response, receipt
