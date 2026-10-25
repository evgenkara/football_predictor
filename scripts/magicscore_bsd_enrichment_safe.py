#!/usr/bin/env python3
"""Bounded BSD historical enrichment using the existing RAW-only collector.

One run per two-hour systemd tick. No fixture creation, identity promotion,
normalization, or alternative HTTP transport. Existing collection command
skips completed capabilities and enforces provider 403/429/remaining guards.
"""
from __future__ import annotations

import argparse
import fcntl
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CYCLE_MAX = 60
DAILY_MAX = 720
PROVIDER_RESERVE = 250
RECENT_RATE_LIMIT = timedelta(hours=2)
ACTIVE_RUN_WINDOW = timedelta(minutes=90)


def allowed_requests(*, used, latest_remaining, cycle_max=CYCLE_MAX,
                     daily_max=DAILY_MAX, reserve=PROVIDER_RESERVE,
                     unlimited=False):
    """Bound requests without borrowing from another provider's allowance."""
    if any(type(x) is not int or x < 0 for x in
           (used, cycle_max, daily_max, reserve)):
        raise ValueError("Invalid BSD budget")
    if latest_remaining is not None and (
        type(latest_remaining) is not int or latest_remaining < 0
    ):
        raise ValueError("Invalid provider quota header")
    if type(unlimited) is not bool:
        raise ValueError("unlimited must be a boolean")
    # Paid BSD has no daily-call share. Cycle pacing, upstream 429,
    # Retry-After, in-flight locks and the provider hold remain in force.
    if unlimited:
        return cycle_max
    available = min(cycle_max, max(0, daily_max - used))
    if latest_remaining is not None:
        available = min(available, max(0, latest_remaining - reserve))
    return available


def enrichment_status_line(*, day, used, remaining, budget, daily_cap, reserve):
    """Pure formatting: paid BSD uses the literal 'unlimited' daily cap."""
    return (
        "BSD ENRICHMENT: day=%s used=%d provider_remaining=%s "
        "cycle_budget=%d daily_cap=%s reserve=%d" %
        (day, used, remaining, budget, daily_cap, reserve)
    )


def main():
    parser = argparse.ArgumentParser(description="BSD safe shared collector")
    parser.add_argument("--live", action="store_true",
                        help="bounded verified LIVE gaps, no product writes")
    args = parser.parse_args()
    # This scheduled collector can run only inside the existing local project.
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
    if not os.environ.get("BSD_API_KEY"):
        print("BSD ENRICHMENT: SKIP missing configured BSD key")
        return 0

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    import django
    django.setup()
    from django.core.management import call_command
    from django.db.models import Sum
    from provider_data.management.commands.collect_bsd_global_enrichment import quota_remaining
    from provider_data.archive_budget import bsd_unlimited
    from provider_data.models import Provider, ProviderFetchRun, ProviderRawSnapshot
    paid = bsd_unlimited()

    lockfile = ROOT / "logs" / "magicscore_bsd_enrichment_safe.lock"
    lockfile.parent.mkdir(parents=True, exist_ok=True)
    with lockfile.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("BSD ENRICHMENT: SKIP another safe cycle running")
            return 0

        provider = Provider.objects.filter(
            slug="bsd_football", is_enabled=True
        ).first()
        if provider is None:
            print("BSD ENRICHMENT: SKIP provider not enabled")
            return 0

        now = datetime.now(timezone.utc)
        # A 429 observed by the archive worker pauses every BSD consumer.
        # Do not retry through the separate live/enrichment client.
        from django.utils.dateparse import parse_datetime
        held = (provider.metadata or {}).get("full_archive_hold_until")
        hold_until = parse_datetime(held) if isinstance(held, str) else None
        if hold_until is not None and (
            hold_until.tzinfo is None or hold_until > now
        ):
            print("BSD ENRICHMENT: SKIP shared provider cooldown")
            return 0
        day = now.replace(hour=0, minute=0, second=0, microsecond=0)
        runs = ProviderFetchRun.objects.filter(
            provider=provider, started_at__gte=day, started_at__lte=now
        )
        if runs.filter(
            status="running",
            started_at__gte=now - ACTIVE_RUN_WINDOW,
        ).exists():
            print("BSD ENRICHMENT: SKIP existing BSD collection in progress")
            return 0

        used = runs.aggregate(total=Sum("request_count"))["total"] or 0
        # RAW snapshots can exist without an accurately finalized run. Count
        # whichever ledger is larger; never sum both and double-charge.
        rows = ProviderRawSnapshot.objects.filter(
            provider=provider, fetched_at__gte=day, fetched_at__lte=now,
        )
        used = max(used, rows.count())
        if rows.filter(http_status=403).exists():
            print("BSD ENRICHMENT: SKIP provider forbidden today")
            return 0
        if rows.filter(
            http_status=429,
            fetched_at__gte=now - RECENT_RATE_LIMIT,
        ).exists():
            print("BSD ENRICHMENT: SKIP provider recently rate-limited")
            return 0

        latest = rows.order_by("-fetched_at", "-pk").values(
            "response_headers"
        ).first()
        remaining = quota_remaining(
            latest["response_headers"] if latest else {}
        )
        if args.live:
            from provider_data.services.bsd_live_collection import (
                LIVE_DAILY_HTTP, MAX_CYCLE_HTTP, VERSION, run_bsd_live
            )
            live_used = (runs.filter(scope_key=VERSION).aggregate(
                total=Sum("request_count"))["total"] or 0)
            budget = allowed_requests(
                used=used, latest_remaining=remaining,
                cycle_max=MAX_CYCLE_HTTP if paid else min(3, MAX_CYCLE_HTTP),
                daily_max=DAILY_MAX, unlimited=paid,
            )
            if not paid:
                budget = min(budget, max(0, LIVE_DAILY_HTTP - live_used))
            if budget <= 0:
                print("BSD LIVE: SKIP quota cap used=%d/%s" %
                      (live_used, "unlimited" if paid else LIVE_DAILY_HTTP))
                return 0
            result = run_bsd_live(provider=provider, quota_left=budget,
                                  now=now)
            print("BSD LIVE: used=%d/%s result=%s" %
                  (live_used + result["http"],
                   "unlimited" if paid else LIVE_DAILY_HTTP, result))
            return 0

        # Free BSD continues respecting 540 non-LIVE and 180 LIVE.
        # Unlimited removes only this artificial daily split.
        from provider_data.services.bsd_live_collection import (
            LIVE_DAILY_HTTP, VERSION
        )
        historical_used = (runs.exclude(scope_key=VERSION).aggregate(
            total=Sum("request_count"))["total"] or 0)
        budget = allowed_requests(
            used=used, latest_remaining=remaining, daily_max=DAILY_MAX,
            unlimited=paid,
        )
        if not paid:
            budget = min(
                budget, max(0, DAILY_MAX - LIVE_DAILY_HTTP - historical_used),
            )
        print(enrichment_status_line(
            day=day.date(), used=used, remaining=remaining, budget=budget,
            daily_cap="unlimited" if paid else DAILY_MAX,
            reserve=0 if paid else PROVIDER_RESERVE,
        ))
        if budget == 0:
            return 0

        # The existing collector writes immutable provider RAW, not product
        # fields. It skips successful/partial/empty capabilities, selects safe
        # canonical links, and stops on 403, 429 or the provider reserve.
        call_command(
            "collect_bsd_global_enrichment",
            min_year=now.year,
            max_requests=budget,
            reserve=0 if paid else PROVIDER_RESERVE,
            sleep=0.4,
            limit_matches=100,
        )
        # Same bounded cycle: turn the newly fetched rich RAW into typed
        # observations, preserving all response keys in immutable snapshots.
        call_command(
            "normalize_bsd_football_details",
            apply=True, limit=150, recent_hours=4,
        )
        return 0


if __name__ == "__main__":
    sys.exit(main())
