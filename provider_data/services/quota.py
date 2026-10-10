from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone as dt_timezone
from typing import Iterable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.db import IntegrityError, transaction
from django.db.models import Q, Sum
from django.utils import timezone

from provider_data.models import (
    CollectionLane,
    ProviderEndpoint,
    ProviderQuotaDebit,
    ProviderQuotaPolicy,
    ProviderQuotaWindow,
    ProviderRequestMetric,
    ProviderRequestReservation,
    QuotaWindowKind,
    QuotaWindowStatus,
    ReservationStatus,
    SemanticStatus,
)


class QuotaDenied(RuntimeError):
    def __init__(self, reason: str, *, policy=None, reset_at=None):
        self.reason = reason
        self.policy = policy
        self.reset_at = reset_at
        super().__init__(reason)


@dataclass(frozen=True)
class QuotaDecision:
    allowed: bool
    reason: str
    cost_units: int
    remaining_units: int | None
    reset_at: datetime | None
    policy_ids: tuple[int, ...] = ()


@dataclass(frozen=True)
class ReservationResult:
    reservation: ProviderRequestReservation
    created: bool


def _zone(policy: ProviderQuotaPolicy) -> ZoneInfo:
    try:
        return ZoneInfo(policy.timezone_name)
    except ZoneInfoNotFoundError as exc:
        raise QuotaDenied("invalid_policy_timezone", policy=policy) from exc


def _calendar_bounds(policy: ProviderQuotaPolicy, now: datetime):
    local = now.astimezone(_zone(policy))
    if policy.window_kind == QuotaWindowKind.CALENDAR_MINUTE:
        start_local = local.replace(second=0, microsecond=0)
        end_local = start_local + timedelta(minutes=1)
    elif policy.window_kind == QuotaWindowKind.CALENDAR_HOUR:
        start_local = local.replace(minute=0, second=0, microsecond=0)
        end_local = start_local + timedelta(hours=1)
    elif policy.window_kind == QuotaWindowKind.CALENDAR_DAY:
        start_local = local.replace(hour=0, minute=0, second=0, microsecond=0)
        next_date = start_local.date() + timedelta(days=1)
        end_local = datetime.combine(
            next_date,
            datetime.min.time(),
            tzinfo=_zone(policy),
        )
    else:
        # A stable state row holds cooldown/header observations. Actual rolling
        # usage is calculated from immutable debit timestamps.
        start_local = datetime(1970, 1, 1, tzinfo=dt_timezone.utc)
        end_local = datetime(2100, 1, 1, tzinfo=dt_timezone.utc)
    return start_local.astimezone(dt_timezone.utc), end_local.astimezone(dt_timezone.utc)


def _applicable_policies(endpoint: ProviderEndpoint, lane: str):
    return ProviderQuotaPolicy.objects.filter(
        provider=endpoint.provider,
        is_enabled=True,
    ).filter(
        Q(endpoint__isnull=True) | Q(endpoint=endpoint),
    ).filter(
        Q(lane="") | Q(lane=lane),
    ).order_by("pk")


def _rolling_used(policy: ProviderQuotaPolicy, now: datetime) -> int:
    if not policy.window_seconds:
        raise QuotaDenied("invalid_rolling_policy", policy=policy)
    cutoff = now - timedelta(seconds=policy.window_seconds)
    value = (
        ProviderQuotaDebit.objects.filter(
            window__policy=policy,
            created_at__gt=cutoff,
        ).aggregate(total=Sum("units"))["total"]
        or 0
    )
    return int(value)


def _effective_remaining(policy, window, used):
    candidates = []
    if not policy.is_unlimited:
        if policy.limit_units is None:
            raise QuotaDenied("unknown_quota", policy=policy)
        candidates.append(max(0, int(policy.limit_units) - int(used)))
    if window is not None and window.observed_remaining is not None:
        candidates.append(int(window.observed_remaining))
    return min(candidates) if candidates else None


def _active_cooldown(policy: ProviderQuotaPolicy, now: datetime):
    """A provider 429 remains authoritative even if UTC midnight intervenes."""
    return (
        ProviderQuotaWindow.objects.filter(
            policy=policy,
            cooldown_until__gt=now,
        )
        .order_by("cooldown_until")
        .values_list("cooldown_until", flat=True)
        .last()
    )


class QuotaManager:
    """Database-backed conservative quota arbitration."""

    def inspect(
        self,
        endpoint: ProviderEndpoint,
        *,
        lane: str,
        cost_units: int | None = None,
        is_critical: bool = False,
        now: datetime | None = None,
    ) -> QuotaDecision:
        now = now or timezone.now()
        cost = int(cost_units if cost_units is not None else endpoint.quota_cost)
        if cost <= 0:
            return QuotaDecision(False, "invalid_cost", cost, 0, None)
        policies = list(_applicable_policies(endpoint, lane))
        if not policies:
            return QuotaDecision(False, "unknown_quota", cost, 0, None)

        narrowest = None
        reset_at = None
        for policy in policies:
            active_cooldown = _active_cooldown(policy, now)
            if active_cooldown:
                return QuotaDecision(
                    False, "cooldown", cost, 0, active_cooldown,
                    tuple(p.pk for p in policies),
                )
            start, end = _calendar_bounds(policy, now)
            window = ProviderQuotaWindow.objects.filter(
                policy=policy,
                window_start=start,
            ).first()
            if window and window.cooldown_until and window.cooldown_until > now:
                return QuotaDecision(
                    False, "cooldown", cost, 0, window.cooldown_until,
                    tuple(p.pk for p in policies),
                )
            used = (
                _rolling_used(policy, now)
                if policy.window_kind == QuotaWindowKind.ROLLING
                else (window.used_units if window else 0)
            )
            remaining = _effective_remaining(policy, window, used)
            reserve = 0 if is_critical else int(policy.reserve_units)
            if remaining is not None and remaining - cost < reserve:
                return QuotaDecision(
                    False, "exhausted", cost, remaining, end,
                    tuple(p.pk for p in policies),
                )
            if remaining is not None:
                narrowest = remaining if narrowest is None else min(narrowest, remaining)
            reset_at = end if reset_at is None else min(reset_at, end)
        return QuotaDecision(
            True, "allowed", cost, narrowest, reset_at,
            tuple(p.pk for p in policies),
        )

    @transaction.atomic
    def reserve(
        self,
        endpoint: ProviderEndpoint,
        *,
        lane: str,
        idempotency_key: str,
        attempt: int = 1,
        cost_units: int | None = None,
        is_critical: bool = False,
        metadata: dict | None = None,
        now: datetime | None = None,
    ) -> ReservationResult:
        now = now or timezone.now()
        if lane not in CollectionLane.values:
            raise QuotaDenied("invalid_lane")
        cost = int(cost_units if cost_units is not None else endpoint.quota_cost)
        if cost <= 0:
            raise QuotaDenied("invalid_cost")

        existing = ProviderRequestReservation.objects.select_for_update().filter(
            provider=endpoint.provider,
            endpoint=endpoint,
            idempotency_key=idempotency_key,
            attempt=attempt,
        ).first()
        if existing:
            return ReservationResult(existing, False)

        policy_ids = list(
            _applicable_policies(endpoint, lane).values_list("pk", flat=True)
        )
        if not policy_ids:
            raise QuotaDenied("unknown_quota")
        policies = list(
            ProviderQuotaPolicy.objects.select_for_update()
            .filter(pk__in=policy_ids)
            .order_by("pk")
        )

        locked_windows = []
        for policy in policies:
            active_cooldown = _active_cooldown(policy, now)
            if active_cooldown:
                raise QuotaDenied(
                    "cooldown", policy=policy, reset_at=active_cooldown,
                )
            start, end = _calendar_bounds(policy, now)
            defaults = {
                "window_end": end,
                "configured_limit": None if policy.is_unlimited else policy.limit_units,
            }
            try:
                window, _ = ProviderQuotaWindow.objects.get_or_create(
                    policy=policy,
                    window_start=start,
                    defaults=defaults,
                )
            except IntegrityError:
                window = ProviderQuotaWindow.objects.get(
                    policy=policy,
                    window_start=start,
                )
            window = ProviderQuotaWindow.objects.select_for_update().get(pk=window.pk)
            window.configured_limit = None if policy.is_unlimited else policy.limit_units
            window.window_end = end
            if window.cooldown_until and window.cooldown_until > now:
                raise QuotaDenied(
                    "cooldown", policy=policy, reset_at=window.cooldown_until,
                )
            used = (
                _rolling_used(policy, now)
                if policy.window_kind == QuotaWindowKind.ROLLING
                else window.used_units
            )
            remaining = _effective_remaining(policy, window, used)
            reserve = 0 if is_critical else int(policy.reserve_units)
            if remaining is not None and remaining - cost < reserve:
                window.status = QuotaWindowStatus.EXHAUSTED
                window.save(update_fields=[
                    "configured_limit", "window_end", "status", "updated_at",
                ])
                raise QuotaDenied("exhausted", policy=policy, reset_at=end)
            locked_windows.append(window)

        reservation = ProviderRequestReservation.objects.create(
            provider=endpoint.provider,
            endpoint=endpoint,
            lane=lane,
            idempotency_key=idempotency_key,
            attempt=attempt,
            cost_units=cost,
            is_critical=is_critical,
            reserved_at=now,
            metadata=metadata or {},
        )
        for window in locked_windows:
            window.used_units += cost
            if window.observed_remaining is not None:
                window.observed_remaining = max(0, window.observed_remaining - cost)
            window.status = QuotaWindowStatus.OPEN
            window.save(update_fields=[
                "configured_limit", "window_end", "used_units",
                "observed_remaining", "status", "updated_at",
            ])
            ProviderQuotaDebit.objects.create(
                reservation=reservation,
                window=window,
                units=cost,
            )
        return ReservationResult(reservation, True)

    @transaction.atomic
    def record_response(
        self,
        reservation: ProviderRequestReservation,
        *,
        http_status: int | None,
        semantic_status: str,
        latency_ms: int | None = None,
        response_size_bytes: int | None = None,
        response_headers: dict | None = None,
        error_code: str = "",
        now: datetime | None = None,
    ) -> ProviderRequestReservation:
        now = now or timezone.now()
        reservation = ProviderRequestReservation.objects.select_for_update().get(
            pk=reservation.pk,
        )
        status_map = {
            SemanticStatus.SUCCESS: ReservationStatus.SUCCEEDED,
            SemanticStatus.PARTIAL: ReservationStatus.SUCCEEDED,
            SemanticStatus.EMPTY: ReservationStatus.EMPTY,
            SemanticStatus.RATE_LIMITED: ReservationStatus.RATE_LIMITED,
        }
        reservation.status = status_map.get(semantic_status, ReservationStatus.FAILED)
        reservation.completed_at = now
        reservation.save(update_fields=["status", "completed_at"])
        allowed_headers = {
            "content-type", "content-length", "date", "retry-after",
            "x-ratelimit-limit", "x-ratelimit-remaining", "x-ratelimit-reset",
            "x-ratelimit-requests-limit", "x-ratelimit-requests-remaining",
            "ratelimit-limit", "ratelimit-remaining", "ratelimit-reset",
            "ratelimit", "ratelimit-policy",
        }
        safe_headers = {
            str(k).lower(): str(v)
            for k, v in (response_headers or {}).items()
            if str(k).lower() in allowed_headers
        }
        ProviderRequestMetric.objects.update_or_create(
            reservation=reservation,
            defaults={
                "http_status": http_status,
                "latency_ms": latency_ms,
                "semantic_status": semantic_status,
                "response_size_bytes": response_size_bytes,
                "error_code": error_code,
                "response_headers": safe_headers,
            },
        )
        self._observe_locked(reservation, safe_headers, now=now)
        return reservation

    def _observe_locked(self, reservation, headers, *, now):
        for debit in reservation.debits.select_related("window__policy"):
            window = ProviderQuotaWindow.objects.select_for_update().get(
                pk=debit.window_id,
            )
            policy = debit.window.policy
            mapping = policy.header_mapping or {}
            if policy.trust_headers:
                remaining = self._header_int(headers, mapping.get("remaining"))
                observed_limit = self._header_int(headers, mapping.get("limit"))
                if remaining is not None:
                    current = window.observed_remaining
                    window.observed_remaining = (
                        remaining if current is None else min(current, remaining)
                    )
                if observed_limit is not None:
                    prior = window.metadata.get("observed_limit")
                    window.metadata["observed_limit"] = (
                        observed_limit if prior is None else min(int(prior), observed_limit)
                    )
            if reservation.status == ReservationStatus.RATE_LIMITED:
                retry_after = self._header_int(headers, "retry-after") or 60
                window.cooldown_until = now + timedelta(seconds=max(1, retry_after))
                window.status = QuotaWindowStatus.COOLDOWN
            window.save(update_fields=[
                "observed_remaining", "metadata", "cooldown_until",
                "status", "updated_at",
            ])

    @staticmethod
    def _header_int(headers: dict, name: str | None):
        if not name:
            return None
        try:
            return max(0, int(float(headers.get(str(name).lower()))))
        except (TypeError, ValueError):
            return None
