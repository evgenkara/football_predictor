"""Run independently metered-by-provider, full-byte archival observations.

No Magicscore daily caps, quota shares, reserves, per-team caps or API-Sports
DailyQuota ledger. Only provider HTTP 429/Retry-After, real entitlement
failures, short pacing and explicit operator stop are respected.

Requires --apply. No production product or prediction/model writes.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import shutil
import time
from datetime import date, timedelta
from email.utils import parsedate_to_datetime

import requests
from django.conf import settings
from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from provider_data.archive_models import ProviderArchiveReceipt, ProviderArchiveTask
from provider_data.archive_plan import (
    API_BASE, BSD_BASE, START_DATE, expand, seed,
    seed_future_calendar, reprioritize_date_backlog,
)
from provider_data.archive_budget import debit, is_live, observe, utc_midnight_tomorrow
from provider_data.archive_pacing import wait_bsd_archive_slot


RECEIPT_HEADERS = frozenset({
    "content-type", "date", "etag", "last-modified", "location",
    "retry-after", "cache-control", "x-cache-status",
    "ratelimit", "ratelimit-policy",
    "x-ratelimit-limit", "x-ratelimit-remaining", "x-ratelimit-reset",
    "x-ratelimit-requests-limit", "x-ratelimit-requests-remaining",
})


def _transport(provider, endpoint, params, *, timeout=45):
    if provider.slug == "api_football":
        key = os.getenv("API_FOOTBALL_API_KEY")
        if not key:
            raise RuntimeError("API_FOOTBALL_API_KEY not configured")
        url = API_BASE + endpoint
        headers = {"x-apisports-key": key}
    elif provider.slug == "bsd_football":
        key = os.getenv("BSD_API_KEY")
        if not key:
            raise RuntimeError("BSD_API_KEY not configured")
        # The official BSD docs point to /api/schema/. The former
        # /openapi.json was a 302 redirect which our archival GET deliberately
        # did not follow, leaving the OpenAPI discovery task blocked.
        url = ("https://sports.bzzoiro.com/api/schema/"
               if endpoint == "/__openapi__"
               else BSD_BASE + endpoint)
        headers = {"Authorization": "Token " + key}
    else:
        raise RuntimeError("Unapproved archive provider")
    headers.update({
        "Accept": "application/json",
        "User-Agent": "Magicscore-Complete-Archive/1.0",
    })
    return url, headers


def _retry_delay(headers, *, default=3600):
    raw = (headers.get("retry-after") or headers.get("Retry-After")
           or "").strip()
    if raw.isdigit():
        return max(30, int(raw))
    try:
        moment = parsedate_to_datetime(raw)
        if moment.tzinfo is not None:
            return max(30, int((moment - timezone.now()).total_seconds()))
    except (ValueError, TypeError, OverflowError):
        pass
    return default


def _acquire(provider, *, quota_mode="all", career_phase=None,
             prefer_player_context=False, prefer_player_season=False,
             prefer_player_bulk=False):
    now = timezone.now()
    with transaction.atomic():
        # Interrupted local process must not strand its cursor forever.
        ProviderArchiveTask.objects.filter(
            provider=provider, status="running",
            updated_at__lt=now - timedelta(minutes=10),
        ).update(status="pending", not_before=now)
        qs = ProviderArchiveTask.objects.filter(
            provider=provider, status__in=("pending", "retry"),
            not_before__lte=now,
        )
        if provider.slug == "api_football" and quota_mode != "all":
            # Q is imported at module level for every quota mode.
            # Restrict a fallback to a bounded class of source-native tasks.
            # The atomic quota debit checks the exact native parameters.
            if quota_mode == "calendar":
                qs = qs.filter(
                    Q(resource_kind="date", endpoint="/fixtures")
                    | Q(resource_kind__in=("league_season", "team_season"),
                        endpoint__in=(
                            "/standings", "/fixtures", "/fixtures/rounds",
                            "/teams", "/teams/statistics",
                        ))
                    | Q(resource_kind="team",
                        endpoint__in=("/teams", "/teams/seasons"))
                    | Q(resource_kind__in=("fixture", "event"),
                        endpoint__in=(
                            "/fixtures/events", "/fixtures/lineups",
                            "/fixtures/statistics", "/fixtures/players",
                            "/injuries",
                        ))
                )
            elif quota_mode == "player":
                qs = qs.filter(
                    Q(resource_kind="player_season", endpoint="/players")
                    | Q(resource_kind="player_team_classification",
                        endpoint="/teams")
                    | Q(resource_kind="player",
                        endpoint__in=(
                            "/players/profiles", "/players/teams",
                            "/players/seasons", "/transfers",
                            "/injuries", "/sidelined", "/trophies",
                        ))
                    | Q(resource_kind="team",
                        endpoint__in=("/players/squads", "/transfers",
                                       "/injuries"))
                    | Q(resource_kind__in=("team_season", "league_season"),
                        endpoint__in=(
                            "/players", "/players/topscorers",
                            "/players/topassists", "/players/topyellowcards",
                            "/players/topredcards",
                        ))
                )
                # During the protected player share, massive team-season pages
                # must never starve native-ID career lookups and season rows.
                # Existing quota debit and identity verification are unchanged.
                if career_phase == "teams":
                    # /players/teams must not queue behind hundreds of
                    # thousands of lower-priority /players/seasons tasks.
                    qs = qs.filter(resource_kind="player", endpoint="/players/teams")
                elif career_phase == "seasons":
                    qs = qs.filter(resource_kind="player", endpoint="/players/seasons")
                elif career_phase == "season":
                    qs = qs.filter(resource_kind="player_season", endpoint="/players")
                elif career_phase == "bulk":
                    # One team-season page can carry full native statistics
                    # for multiple players. Only imminently focused tasks.
                    qs = qs.filter(
                        resource_kind="team_season", endpoint="/players",
                        priority__lte=28,
                    )
                elif career_phase == "context":
                    # Player Center was starved: all requests went to teams,
                    # season discovery and exact seasons while 1,983+ profile,
                    # transfer, absence and trophy jobs sat due for days.
                    # Native player-owner validation still occurs in debit().
                    qs = qs.filter(
                        Q(resource_kind="player", endpoint__in=(
                            "/players/profiles", "/transfers",
                            "/sidelined", "/trophies", "/injuries",
                        )) |
                        Q(resource_kind="team", endpoint="/players/squads")
                    )
                elif career_phase is not None:
                    raise ValueError("Invalid player career phase")
            else:
                raise ValueError("Invalid archive quota mode")
        # Opt-in contemporary-first cutover: keep every immutable receipt
        # and pending task, but do not spend HTTP on old match-date pages.
        # Player career requests (resource_kind=player/player_season) remain.
        if os.getenv("MAGICSCORE_ARCHIVE_CURRENT_ONLY", "0") == "1":
            from django.db.models import Exists, OuterRef
            from provider_data.models import ProviderMatchLink

            oldest_day = now.date() - timedelta(days=2)
            oldest = oldest_day.isoformat()
            qs = qs.exclude(
                resource_kind="date", resource_id__lt=oldest,
            )
            if provider.slug == "bsd_football":
                # Old all-world catalogues are not a useful product queue.
                # Per-player career/transfers and current matches are not
                # resource_kind=index, and remain available for collection.
                qs = qs.exclude(
                    resource_kind="index",
                    endpoint__in=(
                        "/managers/", "/referees/", "/venues/", "/transfers/",
                        "/odds/", "/odds/best/", "/bookmakers/",
                        "/tv-channels/", "/broadcasts/", "/social/",
                        "/worldcup/squads/",
                    ),
                ).exclude(
                    resource_kind="date",
                    endpoint__in=("/transfers/", "/broadcasts/"),
                ).exclude(
                    # OpenAPI-expanded global pagination created millions of
                    # full-archive pages.  It is retained for explicit
                    # backfill, but CURRENT_ONLY must spend HTTP on live,
                    # current calendar and verified match detail instead.
                    resource_kind="openapi_get", params__has_key="offset",
                )
                # Global event/transfer catalogue pages inherited from an
                # old archive window are not a current-data workload.
                # Only fresh date-filtered listings or verified match tasks
                # should continue. Existing player career tasks are kept.
                qs = qs.exclude(
                    endpoint="/events/", params__date_from__lt=oldest,
                ).exclude(
                    endpoint="/events/", resource_kind="index",
                    params__date_from__isnull=True,
                ).exclude(
                    endpoint="/transfers/", resource_kind="index",
                    params__date_from__isnull=True,
                )
            # Old per-fixture details queued years ago are not useful for
            # today's portal. Reopen only verified modern matches, keeping
            # all receipts and task cursors intact for explicit backfill.
            verified_current = ProviderMatchLink.objects.filter(
                provider=provider, external_match_id=OuterRef("resource_id"),
                is_verified=True, is_safe=True,
                match__start_timestamp__gte=now - timedelta(days=2),
            )
            # A tightly bounded, explicit forecast-history task may use
            # the normal provider quota machinery while CURRENT_ONLY remains
            # enabled. Its canonical fixture ID must be verified through
            # football.ExternalMatchId and the match must have completed
            # within the model's frozen 540-day lookback. All unrelated old
            # event/fixture jobs remain blocked by CURRENT_ONLY.
            targeted_history = Q(pk__in=[])
            if provider.slug == "api_football":
                from football.models import ExternalMatchId
                confirmed_history = ExternalMatchId.objects.filter(
                    provider="api_football",
                    external_id=OuterRef("resource_id"),
                    match__status__in=("FT", "AET", "PEN", "FINISHED", "finished"),
                    match__home_score__isnull=False,
                    match__away_score__isnull=False,
                    match__start_timestamp__gte=now - timedelta(days=540),
                    match__start_timestamp__lt=now - timedelta(hours=5),
                )
                qs = qs.alias(
                    _history_confirmed=Exists(confirmed_history),
                )
                targeted_history = Q(
                    endpoint="/fixtures/statistics",
                    resource_kind="fixture", priority=49,
                    _history_confirmed=True,
                )
            qs = qs.alias(
                _current_verified=Exists(verified_current),
            ).exclude(
                Q(resource_kind__in=("event", "fixture"))
                & ~Q(_current_verified=True)
                & ~targeted_history
            )
        qs = qs.order_by("priority", "not_before", "pk")
        if connection.features.has_select_for_update_skip_locked:
            qs = qs.select_for_update(skip_locked=True)
        elif connection.features.has_select_for_update:
            qs = qs.select_for_update()
        task = qs.first()
        if (task is not None and provider.slug == "api_football"
                and quota_mode == "all" and task.priority >= 20
                and not is_live(task)):
            # Normal all-mode priority ordering previously let a large
            # backlog of older /fixtures (priority 20+) monopolize HTTP.
            # Reserve alternating background slots for exact native player
            # seasons and context. LIVE, current/future calendar, and any
            # priority <20 task always win before this fairness rule.
            if prefer_player_bulk:
                bulk = qs.filter(
                    resource_kind="team_season", endpoint="/players",
                    priority__lte=28,
                ).first()
                if bulk is not None:
                    task = bulk
            elif prefer_player_context:
                context = qs.filter(
                    Q(resource_kind="player", endpoint__in=(
                        "/players/profiles", "/transfers", "/sidelined",
                        "/trophies", "/injuries",
                    )) |
                    Q(resource_kind="team", endpoint="/players/squads")
                ).first()
                if context is not None:
                    task = context
            elif prefer_player_season:
                season = qs.filter(
                    resource_kind="player_season", endpoint="/players",
                ).first()
                if season is not None:
                    task = season
        if task is None:
            return None
        task.status = "running"
        task.attempts += 1
        task.save(update_fields=("status", "attempts", "updated_at"))
        return task


def _archive_response(task, body, http_status, response_headers,
                      elapsed_ms, transport_error=""):
    """Atomic durable receipt BEFORE expansion or cursor success marking."""
    try:
        parsed = json.loads(body) if body else None
        json_ok = bool(body) and isinstance(parsed, (dict, list))
    except (UnicodeDecodeError, ValueError):
        parsed = None
        json_ok = False
    headers = {
        str(k).lower(): str(v)
        for k, v in (response_headers or {}).items()
        if str(k).lower() in RECEIPT_HEADERS
    }
    return ProviderArchiveReceipt.objects.create(
        task=task, provider=task.provider,
        endpoint=task.endpoint, params=task.params,
        http_status=http_status,
        observed_at=timezone.now(),
        raw_body_gzip=gzip.compress(body, compresslevel=6, mtime=0),
        raw_body_size=len(body),
        raw_sha256=hashlib.sha256(body).hexdigest(),
        content_type=str(headers.get("content-type") or "")[:120],
        response_headers=headers,
        elapsed_ms=max(0, int(elapsed_ms)),
        transport_error=transport_error[:2000],
        payload_json_valid=json_ok,
        source_date_from=task.source_since,
        provenance={
            "captured_by": "provider_full_archive_v1",
            "temporal_semantics": "received_now_not_historical_snapshot",
            "resource_kind": task.resource_kind,
            "resource_id": task.resource_id,
        },
    ), parsed if json_ok else None


def capture(task, *, session=None, timeout=45, request_fn=None):
    """One GET + one immutable row. Never read or mutate canonical models."""
    url, headers = _transport(task.provider, task.endpoint, task.params,
                              timeout=timeout)
    started = time.monotonic()
    response = None
    error = ""
    try:
        if request_fn is None:
            session = session or requests.Session()
            response = session.get(
                url, headers=headers,
                params=task.params, timeout=timeout, allow_redirects=False,
            )
        else:
            response = request_fn(
                url, headers=headers, params=task.params,
                timeout=timeout, allow_redirects=False,
            )
    except requests.RequestException as exc:
        error = type(exc).__name__ + ": " + str(exc)[:400]
    elapsed = int((time.monotonic() - started) * 1000)
    body = bytes(response.content) if response is not None else b""
    status = response.status_code if response is not None else None
    raw_headers = dict(response.headers) if response is not None else {}
    receipt, parsed = _archive_response(
        task, body, status, raw_headers, elapsed, error,
    )
    return receipt, parsed


def _disk_safe_for_archive():
    """Protect both PostgreSQL's likely root volume and project RAW disk."""
    for path in ("/", str(settings.BASE_DIR)):
        usage = shutil.disk_usage(path)
        if usage.free < max(10 * 1024**3, usage.total // 20):
            return False
    return True


def _seed_through_today(provider, today):
    """Roll forward without rescanning every October date on each restart."""
    last = ProviderArchiveTask.objects.filter(
        provider=provider, resource_kind="date",
        resource_id__gte=START_DATE.isoformat(),
        resource_id__lte=today.isoformat(),
    ).order_by("-resource_id").values_list(
        "resource_id", flat=True,
    ).first()
    try:
        first_missing = date.fromisoformat(last) + timedelta(days=1) if last else START_DATE
    except ValueError:
        first_missing = START_DATE
    # Newly discovered match dates are bounded to the past 48 hours.
    # The old historical archive is retained, but is not re-seeded by
    # a continuous product-focused worker.
    recent_from = today - timedelta(days=2)
    seed(provider, start=max(recent_from, min(first_missing, today)), end=today)
    seed_future_calendar(provider, today=today)
    reprioritize_date_backlog(provider, today=today)


def run(provider, *, max_requests=0, pause_seconds=0.5, timeout=45,
        request_fn=None, auto_seed=False):
    """max_requests=0 means no artificial request cap (explicit --apply only)."""
    if max_requests < 0 or not 0 <= pause_seconds <= 60:
        raise ValueError("Invalid archive runner options")
    if provider.slug not in ("api_football", "bsd_football"):
        raise ValueError("Unsupported provider")
    # Fail closed BEFORE advancing cursors when the key is not configured.
    _transport(provider, "/__check__", {}, timeout=timeout)
    counters = {
        "provider": provider.slug, "requests": 0,
        "receipts": 0, "expanded_tasks": 0,
        "success": 0, "blocked": 0, "failed": 0,
        "status": "COMPLETE",
    }
    seed_day = timezone.now().date()
    if auto_seed:
        # Current matches and future calendar only; history backfill is
        # an explicit one-shot operation, never a perpetual background task.
        _seed_through_today(provider, seed_day)
    hold = (provider.metadata or {}).get("full_archive_hold_until")
    held_until = parse_datetime(hold) if isinstance(hold, str) else None
    if held_until is not None and held_until > timezone.now():
        counters["status"] = "PROVIDER_429_COOLDOWN"
        return counters
    # Opt-in player collector starts on the source-native player lane.
    # Do not acquire discretionary historical tasks which are correctly
    # denied by PLAYER_CALENDAR_RESERVE. Every player request still passes
    # the unchanged atomic shared-ledger debit() quota checks.
    quota_mode = (
        "player" if (provider.slug == "api_football"
                     and os.getenv("MAGICSCORE_ARCHIVE_PLAYER_FIRST") == "1")
        else "all"
    )
    with requests.Session() as session:
        while max_requests == 0 or counters["requests"] < max_requests:
            # No real HTTP while the workstation/DB may be out of space.
            # Fake test HTTP is intentionally independent of host storage.
            if (request_fn is None and counters["requests"] % 100 == 0
                    and not _disk_safe_for_archive()):
                counters["status"] = "DISK_LOW"
                break
            if auto_seed:
                now_day = timezone.now().date()
                if now_day > seed_day:
                    _seed_through_today(provider, now_day)
                    seed_day = now_day
                # No automatic old fixture/event crawling. Preserve player
                # and season-history tasks already queued for Player Center.
            if provider.slug == "api_football" and quota_mode == "player":
                # Weighted phase scheduling: bulk team/season pages enrich
                # many imminent players with one provider request. Keep
                # distinct guaranteed turns for memberships, discovery,
                # biographies/context and individual historic seasons.
                # Provider quota debit and LIVE/calendar limits are unchanged.
                phases = (
                    "teams", "season", "seasons", "context",
                    "season", "bulk", "context", "season",
                )
                turn = counters["requests"] % len(phases)
                task = None
                for offset in range(len(phases)):
                    task = _acquire(
                        provider, quota_mode="player",
                        career_phase=phases[(turn + offset) % len(phases)],
                    )
                    if task is not None:
                        break
                if task is None:
                    task = _acquire(provider, quota_mode="player")
            elif provider.slug == "api_football" and quota_mode == "calendar":
                # After the generic pool hits PLAYER_CALENDAR_RESERVE, the
                # runner enters protected calendar mode. Previously that
                # mode monopolized hundreds of requests before player mode
                # could run. Alternate protected calendar/player turns;
                # debit() still enforces separate native quota caps.
                turn = counters["requests"] % 4
                if turn in (1, 3):
                    preferred = ("season", "context") if turn == 1 else (
                        "context", "season",
                    )
                    task = None
                    for phase in preferred:
                        task = _acquire(
                            provider, quota_mode="player",
                            career_phase=phase,
                        )
                        if task is not None:
                            break
                    if task is None:
                        task = _acquire(provider, quota_mode="player")
                    if task is None:
                        task = _acquire(provider, quota_mode="calendar")
                else:
                    task = _acquire(provider, quota_mode="calendar")
            else:
                # Protect LIVE/calendar; reserve one in eight background
                # turns for bulk team-season pages, alongside context and
                # individual season pages. Exact quota guards still apply.
                fair_player = (
                    provider.slug == "api_football" and quota_mode == "all"
                )
                turn = counters["requests"] % 8
                task = _acquire(
                    provider, quota_mode=quota_mode,
                    prefer_player_context=fair_player and turn in (0, 4),
                    prefer_player_season=fair_player and turn in (2, 6),
                    prefer_player_bulk=fair_player and turn == 3,
                )
            if task is None:
                if provider.slug == "api_football" and quota_mode == "calendar":
                    quota_mode = "player"
                    continue
                break
            if provider.slug == "bsd_football":
                # Concurrent workers must respect a 429 cooldown published
                # by any other worker, not only the startup snapshot.
                from provider_data.models import Provider
                metadata = (
                    Provider.objects.filter(pk=provider.pk)
                    .values_list("metadata", flat=True).first() or {}
                )
                shared_hold = metadata.get("full_archive_hold_until")
                shared_until = (
                    parse_datetime(shared_hold)
                    if isinstance(shared_hold, str) else None
                )
                if shared_until is not None and shared_until > timezone.now():
                    task.status = "pending"
                    task.not_before = shared_until
                    task.save(update_fields=("status", "not_before", "updated_at"))
                    counters["status"] = "PROVIDER_429_COOLDOWN"
                    break
            allowed, reason = debit(task)
            if not allowed:
                task.status = "pending"
                if (reason.startswith("LIVE_DAILY_")
                        or reason in ("UPSTREAM_DAILY_EMPTY",
                                      "BSD_BACKGROUND_DAILY_BUDGET")):
                    task.not_before = utc_midnight_tomorrow()
                else:
                    task.not_before = timezone.now() + timedelta(minutes=2)
                task.last_error = reason
                task.save(update_fields=(
                    "status", "not_before", "last_error", "updated_at",
                ))
                counters["status"] = reason
                # When the discretionary historical pool is exhausted, try
                # calendar first and then player tasks in their own protected
                # shares. Debit still validates *all* provider reservations.
                if (reason in ("PLAYER_CALENDAR_RESERVE", "CALENDAR_DAILY_BUDGET")
                        and provider.slug == "api_football"
                        and quota_mode != "player"):
                    # Explicit opt-in skips calendar once discretionary
                    # quota is reserved; normal scheduling is unchanged.
                    # All requests still pass the atomic debit guards.
                    quota_mode = (
                        "player" if os.getenv("MAGICSCORE_ARCHIVE_PLAYER_FIRST") == "1"
                        else ("calendar" if quota_mode == "all" else "player")
                    )
                    continue
                # A spent live allowance only affects live tasks; other
                # historical requests should still use available quota.
                if reason.startswith("LIVE_DAILY_"):
                    continue
                break
            if pause_seconds:
                time.sleep(pause_seconds)
            try:
                if provider.slug == "bsd_football" and request_fn is None:
                    # Cross-process start-time budget. Never pace synthetic
                    # requests used by offline tests, and never change API
                    # Football traffic or its shared quota ledger.
                    wait_bsd_archive_slot()
                receipt, parsed = capture(
                    task, session=session, timeout=timeout,
                    request_fn=request_fn,
                )
            except Exception as exc:
                # A storage failure MUST NOT mark a request as observed.
                task.status = "retry"
                task.not_before = timezone.now() + timedelta(minutes=5)
                task.last_error = "archive_write_failed:" + type(exc).__name__
                task.save(update_fields=(
                    "status", "not_before", "last_error", "updated_at",
                ))
                raise
            # Reconcile real source daily remainder immediately, including
            # errors and HTTP 429. The debit already included this attempt.
            observe(receipt)
            status = receipt.http_status
            counters["requests"] += 1
            counters["receipts"] += 1
            if status == 429:
                # This is the provider's limit, never an internal quota.
                delay = _retry_delay(receipt.response_headers)
                task.status = "retry"
                task.not_before = timezone.now() + timedelta(seconds=delay)
                # Shared provider cooldown across ALL archive commands/jobs.
                # Avoid pounding a provider with the next queue item after 429.
                with transaction.atomic():
                    from provider_data.models import Provider
                    locked = Provider.objects.select_for_update().get(
                        pk=provider.pk,
                    )
                    meta = dict(locked.metadata or {})
                    meta["full_archive_hold_until"] = task.not_before.isoformat()
                    locked.metadata = meta
                    locked.save(update_fields=("metadata", "updated_at"))
                counters["status"] = "PROVIDER_429"
            elif status in (401, 402):
                task.status = "blocked"
                counters["blocked"] += 1
                counters["status"] = f"PROVIDER_{status}"
            elif status in (403, 404, 400):
                # Preserve denied and missing endpoints as durable evidence.
                # Paid BSD bookmaker best-price data returns 403 on free plans.
                task.status = "blocked"
                task.last_error = (
                    "HTTP_403_ACCESS_DENIED" if status == 403
                    else f"HTTP_{status}"
                )
                counters["blocked"] += 1
            elif status is None or status >= 500:
                task.status = "retry"
                task.not_before = timezone.now() + timedelta(
                    seconds=min(3600, 30 * (2 ** min(task.attempts, 7)))
                )
                counters["failed"] += 1
            elif 200 <= status < 300:
                api_error = (
                    provider.slug == "api_football"
                    and isinstance(parsed, dict)
                    and bool(parsed.get("errors"))
                )
                if api_error:
                    # API-Sports can return HTTP 200 with application-level
                    # errors. Never call that an HTTP error or mark it done.
                    # Preserve the full JSON inside the immutable receipt.
                    task.status = "blocked"
                    task.last_error = "API_APPLICATION_ERROR_HTTP_200"
                    counters["blocked"] += 1
                else:
                    try:
                        if parsed is not None:
                            from provider_data.archive_projection import (
                                project_archive_entities,
                            )
                            project_archive_entities(receipt, parsed)
                            counters["expanded_tasks"] += expand(
                                provider, task, parsed,
                            )
                        if task.refresh_seconds:
                            task.status = "pending"
                            task.not_before = timezone.now() + timedelta(
                                seconds=task.refresh_seconds
                            )
                        else:
                            task.status = "done"
                        counters["success"] += 1
                    except Exception as exc:
                        task.status = "retry"
                        task.not_before = timezone.now() + timedelta(minutes=5)
                        task.last_error = (
                            "expansion_failed:" + type(exc).__name__
                        )
                        counters["failed"] += 1
            else:
                task.status = "blocked"
                task.last_error = (
                    f"HTTP_REDIRECT_{status}" if status in (301, 302, 303, 307, 308)
                    else f"HTTP_{status}"
                )
                counters["blocked"] += 1
            task.last_observed_at = receipt.observed_at
            task.last_http_status = status
            task.last_error = (
                task.last_error
                or receipt.transport_error
                or (f"HTTP_{status}" if task.status == "blocked" else "")
            )
            task.save(update_fields=(
                "status", "not_before", "last_observed_at",
                "last_http_status", "last_error", "updated_at",
            ))
            if status in (429, 401, 402):
                break
    return counters
