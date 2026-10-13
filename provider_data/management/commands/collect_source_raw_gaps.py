"""Conservative incremental RAW accrual using existing collectors only.

Runs before the already installed offline normalization timer. Never contacts a
provider without its existing enabled/consent gate. One GOAL endpoint per tick,
one Saudi foundation per 24h, at most one Promiedos daily board + Gamecenter
probe. Cached responses and source quota ledgers are respected.
"""
from __future__ import annotations

import fcntl
import os
from collections import Counter
from datetime import timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q, Sum
from django.utils import timezone

from provider_data.models import Provider, ProviderFetchRun, ProviderMatchLink, ProviderRawSnapshot

VERSION = "source_raw_accrual_v1"
GOAL_GLOBAL_CAP_24H = 550  # existing GOAL collection script guard 600; keep 50 spare
GOAL_OUR_CAP_24H = 24
GOAL_TYPES = ("statistics", "lineups", "events", "substitutions", "cards")
PROM_FIXTURE_CAP_24H = 46  # existing permitted LIVE collector hard-cap 48
PROM_TZ = ZoneInfo("America/Argentina/Buenos_Aires")


def attempted(provider, now, *, capability=None):
    qs = ProviderFetchRun.objects.filter(
        provider=provider, started_at__gt=now - timedelta(hours=24),
        started_at__lte=now,
    )
    if capability is not None:
        qs = qs.filter(capability=capability)
    return qs.aggregate(total=Sum("request_count"))["total"] or 0


def goal_candidate(provider, now):
    """Most recent known safe finished fixture missing a provider detail.

    All five independent GOAL endpoint types are preserved in RAW, even if
    not yet mapped to a canonical product statistic. Avoid useless cached
    requests. Restrict the horizon to ongoing accumulation, not deep backlog.
    """
    links = list(ProviderMatchLink.objects.filter(
        provider=provider,
        is_safe=True,
        source_kickoff__isnull=False,
        match__status__iexact="finished",
        match__start_timestamp__gte=now - timedelta(days=5),
        match__start_timestamp__lte=now,
    ).select_related("match").order_by("-match__start_timestamp", "-pk")[:500])
    if not links:
        return None
    ids = list({link.external_match_id for link in links})
    existing = set(
        ProviderRawSnapshot.objects.filter(
            provider=provider, external_match_id__in=ids,
            semantic_status__in=("success", "partial", "empty"),
        ).values_list("endpoint", flat=True)
    )
    seen = set()
    for link in links:
        if link.external_match_id in seen:
            continue
        seen.add(link.external_match_id)
        if (
            not link.source_kickoff or
            abs((link.source_kickoff - link.match.start_timestamp).total_seconds()) > 300
        ):
            continue
        for kind in GOAL_TYPES:
            endpoint = f"/fixtures/{link.external_match_id}/{kind}"
            if endpoint not in existing:
                return (link.external_match_id, kind)
    return None


GOAL_INVENTORY_PAGE_SIZE = 100
GOAL_INVENTORY_FRESHNESS_HOURS = 6


def goal_inventory_candidate(provider, now):
    """Collect fresh fixtures even when no safe-linked finished match exists.

    Cursor through GOAL pagination one page per cycle. Preserve all fixture
    inventory RAW, provider-native IDs, and the existing exact resolver.
    No inference of a canonical match identity is performed here.
    """
    for day in (now.date(), (now + timedelta(days=1)).date(),
                (now - timedelta(days=1)).date()):
        day_str = day.isoformat()
        endpoint = f"/fixtures/date/{day_str}"
        recent = list(ProviderRawSnapshot.objects.filter(
            provider=provider, endpoint=endpoint,
            fetched_at__gte=now - timedelta(hours=GOAL_INVENTORY_FRESHNESS_HOURS),
        ).order_by("-fetched_at", "-pk").values(
            "request_params", "payload", "semantic_status",
        )[:150])
        pages = {}
        for snap in recent:
            params = snap["request_params"] or {}
            offset = params.get("offset")
            if type(offset) is int and offset >= 0:
                pages.setdefault(offset, snap)
        # Do not repeatedly attempt a failed network request which had no
        # RAW snapshot (the original GOAL collector records its failed run).
        if ProviderFetchRun.objects.filter(
            provider=provider, scope_key=f"date:{day_str}",
            started_at__gte=now - timedelta(minutes=90),
            status__in=("failed", "running"),
        ).exists():
            continue
        offset = 0
        while offset <= 10000:
            snap = pages.get(offset)
            if snap is None:
                return day_str, offset
            if snap["semantic_status"] not in ("success", "empty"):
                break
            payload = snap["payload"] or {}
            if not isinstance(payload, dict):
                break
            pagination = payload.get("pagination") or {}
            if not isinstance(pagination, dict) or pagination.get("hasMore") is not True:
                break
            offset += GOAL_INVENTORY_PAGE_SIZE
    return None


def goal_can_poll(provider, now):
    if provider is None or not provider.is_enabled:
        return False, "disabled"
    if not (getattr(provider, "base_url", "") or "").strip():
        return False, "unconfigured"
    if attempted(provider, now) >= GOAL_GLOBAL_CAP_24H:
        return False, "global_quota_reserve"
    own = ProviderFetchRun.objects.filter(
        provider=provider,
        started_at__gt=now - timedelta(hours=24),
        started_at__lte=now,
    ).filter(
        Q(scope_key__startswith="details:exact:")
        | Q(scope_key__startswith="date:")
    ).aggregate(total=Sum("request_count"))["total"] or 0
    if own >= GOAL_OUR_CAP_24H:
        return False, "accrual_cap"
    # Zero HTTP when existing source recently replied with forbidden/rate limit.
    blocked = ProviderRawSnapshot.objects.filter(
        provider=provider,
        fetched_at__gte=now - timedelta(hours=12),
        semantic_status__in=("forbidden", "rate_limited"),
    ).exists()
    return (not blocked, "blocked_response" if blocked else "ready")


class Command(BaseCommand):
    help = "Quota-safe RAW accrual using GOAL, permitted Promiedos and Saudi collectors."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **options):
        root = Path(settings.BASE_DIR) / "logs"
        root.mkdir(parents=True, exist_ok=True)
        with (root / "source_raw_accrual.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                self.stdout.write("SOURCE RAW: already collecting; skip")
                return
            self._run(bool(options["apply"]))

    def _run(self, apply):
        now = timezone.now()
        status = Counter()
        provider = Provider.objects.filter(slug="goal_api").first()
        allowed, reason = goal_can_poll(provider, now)
        if allowed:
            selected = goal_candidate(provider, now)
            if selected:
                native_id, kind = selected
                status["goal_eligible"] = 1
                if apply:
                    try:
                        call_command(
                            "collect_goal_api_details",
                            external_id=native_id, endpoint=[kind], limit=1,
                            sleep=0.5, verbosity=0,
                        )
                        status["goal_collector_executed"] = 1
                    except (Exception) as exc:
                        status["goal_error"] = 1
                        self.stderr.write("GOAL RAW: %s" % str(exc)[:200])
            else:
                # Missing-first details may be empty simply because GOAL has
                # not discovered today's fixtures yet. Fill the inventory
                # first; newly discovered safe links become detail candidates
                # on subsequent ticks.
                page = goal_inventory_candidate(provider, now)
                if page is None:
                    status["goal_inventory_current"] = 1
                else:
                    day, offset = page
                    status["goal_inventory_due"] = 1
                    if apply:
                        try:
                            call_command(
                                "collect_goal_api",
                                date=day, limit=GOAL_INVENTORY_PAGE_SIZE,
                                max_pages=1, start_offset=offset, sleep=0.4,
                                verbosity=0,
                            )
                            status["goal_inventory_collector_executed"] = 1
                        except Exception as exc:
                            status["goal_inventory_error"] = 1
                            self.stderr.write("GOAL INVENTORY: %s" % str(exc)[:200])
        else:
            status["goal_" + reason] = 1

        saudi = Provider.objects.filter(slug="saudi_spl_fantasy", is_enabled=True).first()
        if saudi is None:
            status["saudi_disabled"] = 1
        elif ProviderFetchRun.objects.filter(
            provider=saudi, scope_key="saudi_spl:foundation",
            started_at__gte=now - timedelta(hours=24),
        ).exists():
            status["saudi_cooldown"] = 1
        elif ProviderRawSnapshot.objects.filter(
            provider=saudi, semantic_status__in=("forbidden", "rate_limited"),
            fetched_at__gte=now - timedelta(hours=12),
        ).exists():
            status["saudi_blocked"] = 1
        else:
            status["saudi_due"] = 1
            if apply:
                try:
                    # Existing collector issues exactly 2 HTTP requests,
                    # saves bootstrap+fixtures and provider-native IDs.
                    call_command("collect_saudi_spl", verbosity=0)
                    status["saudi_collector_executed"] = 1
                except Exception as exc:
                    status["saudi_error"] = 1
                    self.stderr.write("SAUDI RAW: %s" % str(exc)[:200])

        prom = Provider.objects.filter(slug="promiedos", is_enabled=True).first()
        if not prom or os.getenv("MAGICSCORE_PROMIEDOS_LIVE_ENABLED") != "1":
            status["promiedos_permission_gate"] = 1
        else:
            # Consent scope and current 48-call LIVE quota are shared.
            # Do not launch arbitrary background calls without permission.
            today = now.astimezone(PROM_TZ).date()
            day = today.isoformat()
            runs = ProviderFetchRun.objects.filter(
                provider=prom, capability="fixtures",
                started_at__gt=now - timedelta(hours=24),
            )
            fixture_used = runs.count()
            if fixture_used >= PROM_FIXTURE_CAP_24H:
                status["promiedos_quota_guard"] = 1
            elif not ProviderFetchRun.objects.filter(
                provider=prom, scope_key=f"date:{day}",
                started_at__gte=now - timedelta(hours=24),
            ).exists():
                status["promiedos_board_due"] = 1
                if apply:
                    try:
                        call_command("collect_promiedos", date=day)
                        status["promiedos_board_collected"] = 1
                    except Exception as exc:
                        status["promiedos_board_error"] = 1
                        self.stderr.write("PROM BOARD: %s" % str(exc)[:200])
            elif ProviderRawSnapshot.objects.filter(
                provider=prom, request_key=f"games:{day}", semantic_status="success",
            ).exists() and not ProviderFetchRun.objects.filter(
                provider=prom, scope_key=f"gamecenter:{day}",
                started_at__gte=now - timedelta(hours=24),
            ).exists():
                status["promiedos_gamecenter_due"] = 1
                if apply:
                    try:
                        call_command(
                            "collect_promiedos_gamecenter", date=day,
                            max_requests=1, sleep=1,
                        )
                        status["promiedos_gamecenter_executed"] = 1
                    except Exception as exc:
                        status["promiedos_gamecenter_error"] = 1
                        self.stderr.write("PROM GC: %s" % str(exc)[:200])
            else:
                status["promiedos_cooldown"] = 1

        self.stdout.write("SOURCE RAW: mode=%s %s" % (
            "APPLY" if apply else "PREVIEW", dict(sorted(status.items()))
        ))
