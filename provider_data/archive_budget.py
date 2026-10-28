"""Actual upstream daily allowance, plus one configurable shared live cap.

The upstream's response headers are authoritative. Legacy API-Football
collectors can share their pre-existing quota ledger when explicitly enabled
by the LOCAL systemd unit; tests never touch that file.

Each request is debited before network transport (including timeouts).
HTTP 429 is still honored by the archival runner; this is NOT a substitute
for the provider's enforced account limits.
"""
from __future__ import annotations

import os
import re
from contextlib import contextmanager
from datetime import datetime, time, timedelta, timezone as utc

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from provider_data.archive_models import ProviderArchiveDayUsage, ProviderArchiveReceipt

from data_collector.api_football.paid_quota_policy import (
    active as paid_quota_active, classify_task, share_floor,
    priority_floor as paid_priority_floor,
    CALENDAR_TARGET, PLAYER_TARGET,
)

LIVE_DAILY_MAX = 500  # safe free-plan default
LIVE_HEADROOM_PER_PROVIDER = 250  # safe free-plan default


def live_daily_max():
    """Opt-in archive live budget, not a mandate to generate extra requests."""
    raw = os.getenv("MAGICSCORE_ARCHIVE_LIVE_DAILY_MAX", "500")
    if raw not in ("500", "2000", "2500", "3000"):
        raise ValueError("Archive live cap must be 500, 2000, 2500 or 3000")
    return int(raw)


def bsd_unlimited():
    """Operator-controlled paid entitlement; HTTP 429 still stops the runner."""
    raw = os.getenv("MAGICSCORE_BSD_UNLIMITED", "0")
    if raw not in ("0", "1"):
        raise ValueError("MAGICSCORE_BSD_UNLIMITED must be 0 or 1")
    return raw == "1"


def bsd_background_daily_max():
    """Bound non-LIVE BSD archive traffic even on an unlimited contract."""
    raw = os.getenv("MAGICSCORE_BSD_BACKGROUND_DAILY_MAX", "5000")
    if raw not in ("500", "1000", "2500", "5000", "10000", "20000"):
        raise ValueError("Invalid BSD background daily cap")
    return int(raw)



def is_live(task):
    if task.provider.slug == "api_football":
        return (
            (task.endpoint == "/fixtures" and bool(task.params.get("live")))
            or (task.endpoint == "/odds/live" and live_daily_max() == 500)
            or (task.resource_kind == "live_detail"
                and task.refresh_seconds > 0)
        )
    if task.provider.slug == "bsd_football":
        return (task.endpoint in ("/events/live/", "/fixtures/changes/")
                or (task.resource_kind == "live_detail"
                    and task.refresh_seconds > 0))
    return False


def utc_midnight_tomorrow(now=None):
    now = now or timezone.now()
    tomorrow = now.astimezone(utc.utc).date() + timedelta(days=1)
    return datetime.combine(tomorrow, time(0, 0), tzinfo=utc.utc)


def parse_upstream_headers(slug, headers):
    """Parse vendor-reported daily remaining, not per-minute burst limits."""
    h = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
    if slug == "api_football":
        keys = ("x-ratelimit-requests-limit", "x-ratelimit-requests-remaining")
        try:
            total = int(h[keys[0]]) if keys[0] in h else None
            left = int(h[keys[1]]) if keys[1] in h else None
        except (ValueError, TypeError):
            return None, None
    elif slug == "bsd_football":
        total = left = None
        # BSD advertises daily quota as RateLimit: "football";r=7450;t=...
        value = h.get("ratelimit", "")
        match = re.search(r"(?:^|;)\s*r\s*=\s*(\d+)", value)
        if match:
            left = int(match.group(1))
        if not match and h.get("x-ratelimit-remaining", "").isdigit():
            left = int(h["x-ratelimit-remaining"])
        if h.get("x-ratelimit-limit", "").isdigit():
            total = int(h["x-ratelimit-limit"])
    else:
        return None, None
    if left is not None and not 0 <= left <= 10_000_000:
        left = None
    if total is not None and not 0 < total <= 10_000_000:
        total = None
    return total, left


def _utc_day_bounds(day):
    lo = datetime.combine(day, time(0, 0), tzinfo=utc.utc)
    return lo, lo + timedelta(days=1)


def _already_archived_live(day, *, provider=None):
    lo, hi = _utc_day_bounds(day)
    live_filter = (
        Q(task__provider__slug="api_football",
          task__endpoint="/fixtures", task__params__live="all")
        | Q(task__provider__slug="bsd_football",
            task__endpoint="/events/live/")
        | Q(task__provider__slug="bsd_football",
            task__endpoint="/fixtures/changes/")
        | Q(task__resource_kind="live_detail")
    )
    # In paid mode the 2,500 live-match allocation excludes live
    # bookmaker odds; these draw from the remaining general allowance.
    if live_daily_max() == 500:
        live_filter |= Q(task__provider__slug="api_football",
                         task__endpoint="/odds/live")
    q = ProviderArchiveReceipt.objects.filter(
        observed_at__gte=lo, observed_at__lt=hi,
    ).filter(live_filter)
    if provider is not None:
        q = q.filter(provider=provider)
    return q.count()


def _existing_provider_usage(provider, day):
    lo, hi = _utc_day_bounds(day)
    observations = ProviderArchiveReceipt.objects.filter(
        provider=provider, observed_at__gte=lo, observed_at__lt=hi,
    ).order_by("-observed_at").values_list("response_headers", flat=True)[:40]
    limit = remaining = None
    for h in observations:
        a, b = parse_upstream_headers(provider.slug, h)
        if b is not None:
            limit, remaining = a, b
            break
    requests = ProviderArchiveReceipt.objects.filter(
        provider=provider, observed_at__gte=lo, observed_at__lt=hi,
    ).count()
    return requests, remaining, limit


def _get_locked(scope, day, provider=None):
    """Safe create then row-lock: concurrent provider services share live_all."""
    cached = ProviderArchiveDayUsage.objects.select_for_update().filter(
        day=day, scope=scope,
    ).first()
    if cached is not None:
        return cached
    defaults = {}
    if scope == "live_all":
        defaults["requests"] = _already_archived_live(day)
    elif provider is not None:
        n, left, total = _existing_provider_usage(provider, day)
        defaults.update(
            requests=n, live_requests=_already_archived_live(day, provider=provider),
            upstream_limit=total, upstream_remaining=left,
        )
    obj, _ = ProviderArchiveDayUsage.objects.get_or_create(
        day=day, scope=scope, defaults=defaults,
    )
    return ProviderArchiveDayUsage.objects.select_for_update().get(pk=obj.pk)


@contextmanager
def _shared_legacy_ledger(slug):
    """Optional local-only lock protecting the SAME API key as old collectors."""
    if (slug != "api_football"
            or os.environ.get("MAGICSCORE_ARCHIVE_SHARE_LEGACY_LEDGER") != "1"):
        yield None
        return
    from data_collector.api_football.quota import DailyQuota
    ledger_path = os.environ.get("API_FOOTBALL_QUOTA_LEDGER")
    if not ledger_path:
        raise RuntimeError("API_FOOTBALL_QUOTA_LEDGER required for shared mode")
    ledger = DailyQuota(
        ledger_path, "match_center", {"match_center": 0},
    )
    with ledger.state() as state:
        yield state


def _shared_match_center_floor(legacy):
    """Protect each reserved legacy consumer, including the 10k LIVE share.

    The 7.5k verified tier retains its original 650 LIVE reservation.
    """
    if legacy is None:
        return 0
    from data_collector.api_football.archive_policy import BUDGETS

    used = legacy.get("used") or {}
    today = timezone.now().astimezone(utc.utc).date().isoformat()
    verified_paid = (
        legacy.get("confirmed_api_limit") == 75000
        and legacy.get("quota_status_baselined_day") == today
    )
    if verified_paid:
        protected = {**BUDGETS, "match_center": 10000}
        return 500 + sum(
            max(0, value - used.get(name, 0))
            for name, value in protected.items()
        )
    protected_odds = sum(
        max(0, BUDGETS[name] - used.get(name, 0))
        for name in ("odds", "odds_retry", "odds_m20")
    )
    return 500 + protected_odds + max(0, 650 - used.get("match_center", 0))


def debit(task):
    """Atomic, pre-HTTP debit. Return (allowed, reason) with no network."""
    now = timezone.now()
    day = now.astimezone(utc.utc).date()
    live = is_live(task)
    with _shared_legacy_ledger(task.provider.slug) as legacy:
        # An actual provider-header anomaly freezes the whole shared key,
        # including this separate archive runner. Never circumvent the
        # legacy consumer's fail-closed recovery guard.
        if legacy is not None:
            hold = legacy.get("quota_header_hold")
            if isinstance(hold, dict) and hold.get("day") == now.astimezone(utc.utc).date().isoformat():
                return False, "PROVIDER_HEADER_HOLD"
        with transaction.atomic():
            # Lock global live first, provider second; stable lock order.
            # A paid BSD key does not consume the unrelated API subscription.
            metered_live = live and not (
                task.provider.slug == "bsd_football" and bsd_unlimited()
            )
            global_live = _get_locked("live_all", day) if metered_live else None
            usage = _get_locked(task.provider.slug, day, provider=task.provider)
            cap = live_daily_max()
            if metered_live and global_live.requests >= cap:
                return False, f"LIVE_DAILY_{cap}"
            if (task.provider.slug == "bsd_football" and not live
                    and usage.requests - usage.live_requests
                    >= bsd_background_daily_max()):
                return False, "BSD_BACKGROUND_DAILY_BUDGET"
            # On the paid API tier keep an account-level pool of live quota
            # unused by archive backfill. BSD Unlimited needs no day reserve.
            reserve = (
                cap if task.provider.slug == "api_football" and cap > 500
                else 0 if task.provider.slug == "bsd_football" and bsd_unlimited()
                else LIVE_HEADROOM_PER_PROVIDER
            )
            protected = max(0, reserve - usage.live_requests)
            if now.astimezone(utc.utc).hour == 23 and now.minute >= 50:
                protected = 0  # spend otherwise-unused remainder before reset
            # Paid BSD no longer has a fixed daily allowance. A free-tier
            # header saved earlier today must not trap the new entitlement.
            # Never bypass a 429/Retry-After, enforced in archive_runner.
            quota_known = not (
                task.provider.slug == "bsd_football" and bsd_unlimited()
            ) and usage.upstream_remaining is not None
            # A single explicitly queued /status request can verify the
            # operator's paid API-Football upgrade even while yesterday's
            # 7,500-tier header would otherwise lock all nonlive archive work.
            # This uses a real remaining request on the old plan, is still
            # charged atomically, and does not unlock any historical requests
            # unless the real response advertises 75,000.
            paid_status_probe = False
            if (task.provider.slug == "api_football"
                    and task.endpoint == "/status" and not task.params
                    and usage.upstream_limit in (None, 7500)
                    and (usage.upstream_remaining is None
                         or usage.upstream_remaining > 0)
                    and legacy is not None
                    and not legacy.get("quota_header_hold")):
                from data_collector.api_football.quota import configured_daily_limit
                paid_status_probe = configured_daily_limit() == 75000
            if quota_known:
                if usage.upstream_remaining <= 0:
                    return False, "UPSTREAM_DAILY_EMPTY"
                if (not live and usage.upstream_remaining <= protected
                        and not paid_status_probe):
                    return False, "LIVE_RESERVE"
            if legacy is not None and not paid_status_probe:
                from data_collector.api_football.quota import configured_daily_limit
                if (configured_daily_limit() == 75000 and not (
                    legacy.get("confirmed_api_limit") == 75000
                    and legacy.get("quota_status_baselined_day")
                    == now.astimezone(utc.utc).date().isoformat()
                )):
                    return False, "PROVIDER_TIER_UNVERIFIED"
                # The one preexisting paid entitlement /status probe is
                # separately constrained by a real, positive old-tier
                # provider header and never runs under a header anomaly.
                # Protect the verified Match Center reservation and the
                # other consumers before giving anything to full_archive.
                # Check BOTH snapshots: provider receipt can be newer than
                # the ledger, but neither is permission to bypass the other.
                if paid_quota_active(legacy, now=now):
                    category = classify_task(task, year=now.year)
                    if category == "calendar" and task.resource_kind in (
                        "fixture", "event",
                    ):
                        # Fixture detail can use calendar context quota only
                        # for an exact verified contemporary match.
                        from provider_data.models import ProviderMatchLink
                        valid = ProviderMatchLink.objects.filter(
                            provider=task.provider,
                            external_match_id=task.resource_id,
                            is_verified=True, is_safe=True,
                            match__start_timestamp__gte=now - timedelta(days=2),
                            match__start_timestamp__lte=now + timedelta(days=14),
                        ).exists()
                        if not valid:
                            category = "other"
                    # Future LIVE and Match Center, research/odds,
                    # calendar, and provider safety remain protected.
                    # Only player/calendar calls can spend their own shares.
                    if category == "calendar":
                        # 1k P1 remains a hard cap even though it may
                        # preempt unspent P2 player reservation.
                        if legacy["used"].get("calendar", 0) >= CALENDAR_TARGET:
                            return False, "CALENDAR_DAILY_BUDGET"
                        floor = paid_priority_floor(legacy, "calendar")
                    elif category == "player":
                        if legacy["used"].get("player_career", 0) >= PLAYER_TARGET:
                            return False, "PLAYER_DAILY_BUDGET"
                        floor = paid_priority_floor(legacy, "player")
                    else:
                        # Never lend any product reservation to P3 tasks.
                        floor = share_floor(legacy)
                    # The 1k safety reserve remains untouched until a
                    # verified remaining-day LIVE demand forecast is present.
                else:
                    floor = _shared_match_center_floor(legacy)
                available = legacy["remaining"]
                if usage.upstream_remaining is not None:
                    available = min(available, usage.upstream_remaining)
                if available <= floor:
                    return False, (
                        "PLAYER_CALENDAR_RESERVE"
                        if paid_quota_active(legacy, now=now)
                        else "MATCH_CENTER_RESERVE"
                    )
                if usage.upstream_remaining is None:
                    # Without a real provider header, the shared ledger is
                    # the conservative account-level source of truth.
                    if not live and legacy["remaining"] <= protected:
                        return False, "LIVE_RESERVE"
            usage.requests += 1
            if live:
                usage.live_requests += 1
                if metered_live:
                    global_live.requests += 1
                    global_live.save(update_fields=("requests", "updated_at"))
            if quota_known:
                usage.upstream_remaining -= 1
            elif task.provider.slug == "bsd_football" and bsd_unlimited():
                # Drop a stale finite free-tier counter on paid cutover.
                usage.upstream_remaining = None
            usage.save(update_fields=(
                "requests", "live_requests", "upstream_remaining", "updated_at",
            ))
            if legacy is not None:
                legacy["remaining"] = max(0, legacy["remaining"] - 1)
                used = legacy["used"]
                used["full_archive"] = used.get("full_archive", 0) + 1
                if (task.provider.slug == "api_football"
                        and paid_quota_active(legacy, now=now)):
                    # Category was already verified before the debit.
                    if category == "player":
                        used["player_career"] = used.get("player_career", 0) + 1
                    elif category == "calendar":
                        used["calendar"] = used.get("calendar", 0) + 1
            return True, "OK"


def observe(receipt):
    """Reconcile vendor-reported daily remainder into both quota trackers."""
    now = receipt.observed_at
    day = now.astimezone(utc.utc).date()
    limit, left = parse_upstream_headers(
        receipt.provider.slug, receipt.response_headers,
    )
    if left is None:
        return
    with _shared_legacy_ledger(receipt.provider.slug) as legacy:
        with transaction.atomic():
            usage = _get_locked(receipt.provider.slug, day,
                                provider=receipt.provider)
            # Real HTTP response is more authoritative than local estimates.
            usage.upstream_remaining = left
            usage.upstream_limit = limit or usage.upstream_limit
            usage.source_observed_at = now
            usage.save(update_fields=(
                "upstream_remaining", "upstream_limit",
                "source_observed_at", "updated_at",
            ))
            if legacy is not None:
                # ONLY an authenticated and schema-validated /status reply
                # can activate the operator-configured 75k tier. An arbitrary
                # /fixtures or /countries response header is not entitlement
                # proof and must never reset the account allowance.
                from data_collector.api_football.quota import configured_daily_limit
                verified = None
                if (receipt.endpoint == "/status"
                        and receipt.http_status == 200
                        and limit == 75000
                        and configured_daily_limit() == 75000):
                    from scripts.api_football_quota_reconcile import verified_remaining
                    try:
                        verified = verified_remaining(receipt.json())
                    except (OSError, ValueError, TypeError):
                        verified = None
                if verified is not None:
                    # In a shared-key system, /status is a time-bounded
                    # observation: trust the smaller of the header and body.
                    # A prior day's 7.5k ledger may be rebased once today.
                    safe_remaining = min(left, verified)
                    today = day.isoformat()
                    if (legacy.get("confirmed_api_limit") != 75000
                            or legacy.get("quota_status_baselined_day") != today):
                        legacy["remaining"] = safe_remaining
                    else:
                        legacy["remaining"] = min(
                            legacy["remaining"], safe_remaining
                        )
                    legacy["confirmed_api_limit"] = 75000
                    legacy["quota_status_baselined_day"] = today
                    legacy["quota_status_baselined_utc"] = now.isoformat()
                else:
                    # No inferred upgrades: never increase from unverified
                    # headers or downgrade verified allowances accidentally.
                    legacy["remaining"] = min(legacy["remaining"], left)


def daily_status():
    day = timezone.now().astimezone(utc.utc).date()
    return list(ProviderArchiveDayUsage.objects.filter(day=day).values(
        "scope", "requests", "live_requests",
        "upstream_limit", "upstream_remaining", "source_observed_at",
    ).order_by("scope"))
