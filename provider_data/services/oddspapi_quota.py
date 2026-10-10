from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone as dt_timezone
from typing import Any

from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from provider_data.models import (
    CollectionLane,
    Provider,
    ProviderEndpoint,
    ProviderQuotaPolicy,
    ProviderQuotaWindow,
    QuotaWindowKind,
    SemanticStatus,
)
from provider_data.services.quota import QuotaDenied, QuotaManager, ReservationResult
from provider_data.services.quota_runtime import assert_shared_quota_database


ODDSPAPI_PROVIDER_SLUG = "oddspapi"
ODDSPAPI_DAILY_LIMIT = 250
ODDSPAPI_SAFETY_RESERVE = 5
ODDSPAPI_POLICY_NAME = "oddspapi-free-calendar-day-utc"
ODDSPAPI_ENDPOINT_KEY = "fixtures"


class OddsPapiQuotaDuplicate(RuntimeError):
    def __init__(self, reservation):
        self.reservation = reservation
        super().__init__("oddspapi_request_already_accounted")


@dataclass(frozen=True)
class OddsPapiQuotaReceipt:
    reservation: Any
    window_key: str


def utc_day_start(now: datetime) -> datetime:
    return now.astimezone(dt_timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)


def next_utc_day(now: datetime) -> datetime:
    return utc_day_start(now) + timedelta(days=1)


def request_fingerprint(path: str, params: dict[str, Any] | None = None) -> str:
    safe_params = {
        str(key): value for key, value in (params or {}).items()
        if str(key).casefold() not in {"apikey", "api_key"} and value is not None
    }
    raw = json.dumps(["/" + path.lstrip("/"), sorted(safe_params.items())], separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def configure_oddspapi_quota(provider: Provider, *, now: datetime | None = None) -> ProviderQuotaPolicy:
    if provider.slug != ODDSPAPI_PROVIDER_SLUG:
        raise ValueError("configure_oddspapi_quota requires oddspapi provider")
    now = now or timezone.now()
    existing = ProviderQuotaPolicy.objects.filter(
        provider=provider, endpoint__isnull=True, name=ODDSPAPI_POLICY_NAME, lane="",
    ).first()
    metadata = dict(existing.metadata if existing else {})
    metadata.setdefault("ledger_complete_from_utc", next_utc_day(now).isoformat())
    metadata.update({
        "confirmed_limit": ODDSPAPI_DAILY_LIMIT,
        "confirmed_reset": "00:00 UTC",
        "accounting": "all_transport_attempts",
        "plan": "free_250_requests_per_day",
    })
    policy, _ = ProviderQuotaPolicy.objects.update_or_create(
        provider=provider, endpoint=None, name=ODDSPAPI_POLICY_NAME, lane="",
        defaults={
            "window_kind": QuotaWindowKind.CALENDAR_DAY,
            "limit_units": ODDSPAPI_DAILY_LIMIT,
            "is_unlimited": False,
            "window_seconds": None,
            "timezone_name": "UTC",
            "reserve_units": ODDSPAPI_SAFETY_RESERVE,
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


@transaction.atomic
def confirm_oddspapi_window(
    policy: ProviderQuotaPolicy,
    *,
    now: datetime,
    confirmed_remaining: int,
    confirmed_reset: datetime,
    evidence: str,
) -> ProviderQuotaWindow:
    """Unlock one UTC window after an operator verifies provider quota state."""
    start = utc_day_start(now)
    end = next_utc_day(now)
    reset = confirmed_reset.astimezone(dt_timezone.utc)
    if reset != end:
        raise ValueError("confirmed reset must equal the next 00:00 UTC boundary")
    if not 0 <= confirmed_remaining <= ODDSPAPI_DAILY_LIMIT:
        raise ValueError("confirmed remaining must be in 0..250")
    locked = ProviderQuotaPolicy.objects.select_for_update().get(pk=policy.pk)
    window, _ = ProviderQuotaWindow.objects.get_or_create(
        policy=locked,
        window_start=start,
        defaults={"window_end": end, "configured_limit": ODDSPAPI_DAILY_LIMIT},
    )
    window = ProviderQuotaWindow.objects.select_for_update().get(pk=window.pk)
    if int(window.used_units) + confirmed_remaining > ODDSPAPI_DAILY_LIMIT:
        raise ValueError("confirmed remaining conflicts with accounted usage")
    window.observed_remaining = min(
        confirmed_remaining,
        window.observed_remaining if window.observed_remaining is not None else confirmed_remaining,
    )
    window.metadata = {
        **window.metadata,
        "remaining_confirmed_at": timezone.now().isoformat(),
        "reset_confirmed_at": reset.isoformat(),
        "confirmation_evidence": evidence,
    }
    window.save(update_fields=["observed_remaining", "metadata", "updated_at"])
    locked.metadata = {
        **locked.metadata,
        "ledger_complete_from_utc": start.isoformat(),
        "current_window_confirmed_reset": reset.isoformat(),
    }
    locked.save(update_fields=["metadata", "updated_at"])
    return window


class OddsPapiQuotaCoordinator:
    def __init__(self, provider: Provider, *, manager: QuotaManager | None = None):
        if provider.slug != ODDSPAPI_PROVIDER_SLUG:
            raise ValueError("OddsPapiQuotaCoordinator requires oddspapi provider")
        self.provider = provider
        self.manager = manager or QuotaManager()
        assert_shared_quota_database()

    def _policy(self) -> ProviderQuotaPolicy:
        policy = ProviderQuotaPolicy.objects.filter(
            provider=self.provider, endpoint__isnull=True,
            name=ODDSPAPI_POLICY_NAME, lane="", is_enabled=True,
        ).first()
        if policy is None:
            raise QuotaDenied("oddspapi_quota_policy_missing")
        if (policy.limit_units != ODDSPAPI_DAILY_LIMIT or policy.timezone_name != "UTC"
                or policy.window_kind != QuotaWindowKind.CALENDAR_DAY):
            raise QuotaDenied("oddspapi_quota_policy_invalid", policy=policy)
        return policy

    def _assert_known(self, now: datetime) -> ProviderQuotaPolicy:
        policy = self._policy()
        cutoff = parse_datetime(str((policy.metadata or {}).get("ledger_complete_from_utc") or ""))
        if cutoff is None:
            raise QuotaDenied("oddspapi_quota_remaining_unknown", policy=policy)
        if timezone.is_naive(cutoff):
            cutoff = timezone.make_aware(cutoff, dt_timezone.utc)
        if utc_day_start(now) < cutoff.astimezone(dt_timezone.utc):
            raise QuotaDenied("oddspapi_quota_remaining_unknown", policy=policy, reset_at=cutoff)
        start, end = utc_day_start(now), next_utc_day(now)
        window = ProviderQuotaWindow.objects.filter(policy=policy, window_start=start).first()
        if start == cutoff.astimezone(dt_timezone.utc):
            metadata = window.metadata if window else {}
            confirmed_reset = parse_datetime(str(metadata.get("reset_confirmed_at") or ""))
            if window is None or window.observed_remaining is None or confirmed_reset is None:
                raise QuotaDenied("oddspapi_quota_confirmation_missing", policy=policy, reset_at=end)
            if confirmed_reset.astimezone(dt_timezone.utc) != end:
                raise QuotaDenied("oddspapi_quota_reset_mismatch", policy=policy, reset_at=end)
        return policy

    def endpoint(self) -> ProviderEndpoint:
        try:
            return ProviderEndpoint.objects.get(
                provider=self.provider, key=ODDSPAPI_ENDPOINT_KEY, is_enabled=True,
            )
        except ProviderEndpoint.DoesNotExist as exc:
            raise QuotaDenied("oddspapi_endpoint_missing:fixtures") from exc

    def inspect(self, *, now: datetime | None = None):
        now = now or timezone.now()
        self._assert_known(now)
        return self.manager.inspect(self.endpoint(), lane=CollectionLane.HISTORICAL, now=now)

    def reserve(self, path: str, *, params: dict[str, Any] | None = None,
                source: str, now: datetime | None = None,
                require_complete_ledger: bool = True) -> OddsPapiQuotaReceipt:
        now = now or timezone.now()
        self._assert_known(now) if require_complete_ledger else self._policy()
        fingerprint = request_fingerprint(path, params)
        day = utc_day_start(now).date().isoformat()
        result: ReservationResult = self.manager.reserve(
            self.endpoint(), lane=CollectionLane.HISTORICAL,
            idempotency_key=f"oddspapi:{day}:{fingerprint}",
            metadata={"collector": source, "request_fingerprint": fingerprint}, now=now,
        )
        if not result.created:
            raise OddsPapiQuotaDuplicate(result.reservation)
        return OddsPapiQuotaReceipt(result.reservation, day)

    def record_response(self, receipt: OddsPapiQuotaReceipt, *, status: int | None,
                        headers: dict[str, Any], size: int, error: str = "",
                        now: datetime | None = None):
        semantic = (
            SemanticStatus.RATE_LIMITED if status == 429 else
            SemanticStatus.SUCCESS if status is not None and 200 <= status < 300 else
            SemanticStatus.ERROR
        )
        return self.manager.record_response(
            receipt.reservation, http_status=status, semantic_status=semantic,
            response_size_bytes=size, response_headers=headers, error_code=error[:64],
            now=now,
        )
