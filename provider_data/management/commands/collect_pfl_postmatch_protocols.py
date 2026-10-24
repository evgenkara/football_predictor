"""Opt-in bounded official PFL postmatch protocol acquisition (never LIVE).

Two official pages per strictly proven finished match: printable team lists
and event-rich match view. Always preserve original HTTP=200 HTML; do not
guess event types from unlabeled icons. Never enable the staged PFL provider.
"""
from __future__ import annotations

import hashlib
import re
import time
from datetime import timedelta
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from provider_data.models import (
    Provider, ProviderFetchRun, ProviderMatchLink,
    ProviderRawSnapshot, ProviderSnapshotCapability,
)
from provider_data.services.pfl_postmatch_protocol import (
    VERSION, match_lineup_response, verified_finished_link,
)

MAX_MATCHES = 2
MAX_DAILY_HTTP = 16
MAX_PFL_TOTAL_HTTP = 40  # Shared safety ceiling with registered-roster requests.
# Deliberate, manual one-shot mode only. Standard timers keep 16/40.
# Allows 57 two-page matches, including existing hourly receipts, while
# retaining a hard ceiling and shared roster accounting.
BACKFILL_DAILY_HTTP = 200
BACKFILL_PFL_TOTAL_HTTP = 240
BACKFILL_GAP_SECONDS = 3.0
RETRY_HOURS = 72
MAX_HTML = 1_200_000
PREFIX = "pfl:protocol:"


def collect(*, apply=False, max_matches=MAX_MATCHES, native_match_ids=None, backfill=False):
    if type(backfill) is not bool:
        raise ValueError("backfill flag must be boolean")
    daily_cap = BACKFILL_DAILY_HTTP if backfill else MAX_DAILY_HTTP
    total_cap = BACKFILL_PFL_TOTAL_HTTP if backfill else MAX_PFL_TOTAL_HTTP
    if type(max_matches) is not int or not 1 <= max_matches <= MAX_MATCHES:
        raise ValueError("max_matches must be 1..2")
    if native_match_ids is not None:
        if (
            not isinstance(native_match_ids, (list, tuple))
            or not 1 <= len(native_match_ids) <= MAX_MATCHES
            or len(native_match_ids) != len(set(native_match_ids))
            or any(
                not isinstance(native, str)
                or not re.fullmatch(r"[1-9][0-9]{0,11}", native)
                for native in native_match_ids
            )
        ):
            raise ValueError("native_match_ids must contain 1-2 unique PFL IDs")
    provider = Provider.objects.filter(slug="pfl_official").first()
    if provider is None or provider.is_enabled:
        return {"status": "PFL_STAGING_GATE", "http": 0}
    now = timezone.now()
    used = ProviderFetchRun.objects.filter(
        provider=provider, scope_key__startswith=PREFIX,
        started_at__gte=now - timedelta(hours=24),
    ).count()
    roster_used = ProviderFetchRun.objects.filter(
        provider=provider, scope_key__startswith="pfl:roster:",
        started_at__gte=now - timedelta(hours=24),
    ).count()
    remaining = max(0, min(
        daily_cap - used, total_cap - used - roster_used,
    ))
    candidates = ProviderMatchLink.objects.filter(
        provider=provider, is_safe=True,
        match__status="finished",
        match__start_timestamp__gte=now - timedelta(days=45),
        match__start_timestamp__lte=now - timedelta(hours=2),
    )
    # Opt-in source sampling never bypasses the existing identity, 45-day
    # horizon, 72-hour cooldown, staging-disabled or HTTP budget gates.
    if native_match_ids is not None:
        candidates = candidates.filter(external_match_id__in=native_match_ids)
    candidate_links = candidates.select_related(
        "provider", "match", "match__home_team", "match__away_team",
    ).order_by("-match__start_timestamp", "-pk")[:120]
    due = []
    for link in candidate_links:
        if not verified_finished_link(link):
            continue
        native = link.external_match_id
        needed = [
            kind for kind in ("print", "index")
            if not ProviderRawSnapshot.objects.filter(
                provider=provider, endpoint=f"/game/{kind}/{native}",
                semantic_status="success",
                collector_version=VERSION,
            ).exists()
        ]
        if not needed:
            continue
        # A refused page is never retried within its cooldown. Successful
        # print snapshots must not hide unfinished index/raw collection.
        needed = [
            kind for kind in needed if not ProviderFetchRun.objects.filter(
                provider=provider, scope_key=PREFIX + native + ":" + kind,
                started_at__gte=now - timedelta(hours=RETRY_HOURS),
            ).exists()
        ]
        if needed and len(due) < max_matches and remaining >= len(needed):
            due.append((link, needed))
            remaining -= len(needed)
    result = {"eligible": len(due), "http": 0, "raw": 0,
              "print_validated": 0, "failed": 0,
              "daily_remaining": max(0, min(
                  daily_cap - used,
                  total_cap - used - roster_used,
              ))}
    if not apply:
        result["status"] = "PREVIEW"
        return result
    abort = False
    for link, requested in due:
        for kind in requested:
            # Save a durable HTTP debit before making a request.
            native = link.external_match_id
            key = PREFIX + native + ":" + kind
            with transaction.atomic():
                locked = Provider.objects.select_for_update().get(pk=provider.pk)
                current = timezone.now()
                spent = ProviderFetchRun.objects.filter(
                    provider=locked, scope_key__startswith=PREFIX,
                    started_at__gte=current - timedelta(hours=24),
                ).count()
                combined = ProviderFetchRun.objects.filter(
                    provider=locked,
                    started_at__gte=current - timedelta(hours=24),
                    scope_key__startswith="pfl:roster:",
                ).count()
                if (locked.is_enabled or spent >= daily_cap
                        or spent + combined >= total_cap):
                    abort = True
                    break
                if ProviderFetchRun.objects.filter(
                    provider=locked, scope_key=key,
                    started_at__gte=current - timedelta(hours=RETRY_HOURS),
                ).exists():
                    continue
                run = ProviderFetchRun.objects.create(
                    provider=locked, capability="lineups" if kind == "print" else "events",
                    scope_key=key,
                    scope={"pfl_match_id": native, "canonical_match_id": link.match_id,
                           "kind": kind},
                    request_count=1,
                )
            if result["http"]:
                time.sleep(BACKFILL_GAP_SECONDS if backfill else 0.75)
            result["http"] += 1
            path = f"/game/{kind}/{native}"
            html = None
            outcome = None
            err = ""
            http_status = None
            try:
                req = Request(
                    "https://pfl.ua" + path,
                    headers={"User-Agent": "Magicscore-PFL-Postmatch/1.0",
                             "Accept": "text/html"},
                )
                with urlopen(req, timeout=12) as response:
                    http_status = response.status
                    if http_status != 200:
                        raise ValueError("Unexpected HTTP status")
                    raw_bytes = response.read(MAX_HTML + 1)
                if not 200 <= len(raw_bytes) <= MAX_HTML:
                    raise ValueError("Invalid PFL HTML size")
                html = raw_bytes.decode("utf-8")
                if "<html" not in html[:1200].lower():
                    raise ValueError("PFL returned non-HTML content")
                outcome = "success"
                if kind == "print":
                    # Printed score and XI both have to pass independently.
                    match_lineup_response(link, html)
                    result["print_validated"] += 1
            except (HTTPError, URLError, OSError, ValueError, UnicodeError) as exc:
                err = "HTTP_" + str(exc.code) if isinstance(exc, HTTPError) else type(exc).__name__
                if isinstance(exc, HTTPError):
                    http_status = exc.code
                outcome = "error"
                result["failed"] += 1
                if isinstance(exc, (HTTPError, URLError, OSError)):
                    abort = True
            stamp = timezone.now()
            with transaction.atomic():
                run.finished_at = stamp
                run.status = "success" if outcome == "success" else "failed"
                run.success_count = int(outcome == "success")
                run.error_count = int(outcome != "success")
                run.error = err
                run.save(update_fields=[
                    "finished_at", "status", "success_count", "error_count", "error",
                ])
                if html is not None:
                    data = html.encode("utf-8")
                    snap = ProviderRawSnapshot.objects.create(
                        provider=provider, fetch_run=run,
                        capability="lineups" if kind == "print" else "events",
                        phase="postmatch", endpoint=path,
                        request_key=key,
                        external_match_id=native,
                        external_tournament_id=link.external_tournament_id,
                        fetched_at=stamp, http_status=200,
                        semantic_status=outcome, payload={"html": html},
                        payload_size_bytes=len(data),
                        content_sha256=hashlib.sha256(data).hexdigest(),
                        collector_version=VERSION,
                        schema_version="public_html_v1",
                        metadata={"official_source": True,
                                  "canonical_match_id": link.match_id,
                                  "model_eligible": False,
                                  "event_types_verified": False},
                    )
                    ProviderSnapshotCapability.objects.create(
                        snapshot=snap, capability=snap.capability,
                        semantic_status=outcome,
                        item_count=22 if kind == "print" and outcome == "success" else 0,
                    )
                    result["raw"] += 1
            if abort:
                break
        if abort:
            break
    if abort:
        result["stopped"] = "PFL_PROVIDER_FAILURE_OR_QUOTA"
    return result


class Command(BaseCommand):
    help = "Bounded opt-in PFL finished-match official HTML RAW capture"

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--max-matches", type=int, default=MAX_MATCHES)
        parser.add_argument(
            "--native-match-ids",
            help="Optional 1-2 exact PFL /game/ IDs, comma-separated; "
                 "verified canonical links and all HTTP gates still required.",
        )

    def handle(self, *args, **opts):
        native_ids = opts["native_match_ids"]
        if native_ids is not None:
            native_ids = native_ids.split(",")
        self.stdout.write("PFL POSTMATCH COLLECT: " + repr(collect(
            apply=opts["apply"], max_matches=opts["max_matches"],
            native_match_ids=native_ids,
        )))
