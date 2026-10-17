"""BSD LIVE gap collector using the existing BSDClient and RAW schema.

Called inside the existing Match Center timer through the shared BSD flock.
No alternate identity resolver, no model or score writes, no new table.
Historical BSD collector uses the same DB run ledger and lock.
"""
from __future__ import annotations

import hashlib
import json
from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from football.models import RawMatchData
from provider_data.adapters.bsd_football import BSDClient
from provider_data.archive_budget import bsd_unlimited
from provider_data.services.bsd_identity import ensure_bsd_verified
from provider_data.management.commands.collect_bsd_global_enrichment import (
    classify, quota_remaining,
)
from provider_data.models import (
    ProviderFetchRun, ProviderMatchLink, ProviderRawSnapshot,
    ProviderSnapshotCapability,
)

VERSION = "bsd_live_gap_v1"
BOARD_INTERVAL = timedelta(minutes=10)
DETAIL_INTERVAL = timedelta(minutes=15)
MAX_CYCLE_HTTP = 12  # paid only; free path keeps its previous three-call cycle
LIVE_DAILY_HTTP = 180
# A single primary provider can change its response shape. Keep it ALL in RAW.
DETAILS = (
    ("team_match_stats", "stats", "statistics"),
    ("lineups", "lineups", "lineups"),
    ("events", "incidents", "event"),
)


def rows_from_live(payload):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("results", "events"):
            if isinstance(payload.get(key), list):
                return payload[key]
    return []


def gap_candidates(links, api_observations, bsd_recent, *, now, max_details=2):
    """Fairly select only stale/missing primary capabilities for verified fixtures.

    Inputs are in-memory; all values are already read from local DB. No HTTP.
    bsd_recent is a set of (native event id, capability) recently captured.
    """
    ranked = []
    for link in links:
        fixture = link.match
        if (link.source_kickoff is None
                or abs((link.source_kickoff - fixture.start_timestamp).total_seconds()) > 300
                or fixture.status.lower() != "live"
                or not fixture.start_timestamp <= now):
            continue
        eid = str(link.external_match_id)
        for capability, kind, primary_kind in DETAILS:
            if (eid, capability) in bsd_recent:
                continue
            observation = api_observations.get((fixture.pk, primary_kind))
            has_fresh = False
            if observation is not None:
                fetched, payload = observation
                data = payload.get("response") if isinstance(payload, dict) else None
                has_fresh = (
                    fetched is not None and fetched >= now - DETAIL_INTERVAL
                    and isinstance(data, list) and len(data) > 0
                )
            if has_fresh:
                continue
            # Prefer stats, then lineups, then events. Break ties by the
            # oldest kickoff and fixture PK for deterministic fair paging.
            priority = {"stats": 0, "lineups": 1, "incidents": 2}[kind]
            ranked.append((priority, fixture.start_timestamp, fixture.pk,
                           eid, capability, kind, link))
    ranked.sort(key=lambda x: x[:4])
    # Per-cycle 2 HTTP details; avoid spending both on the same fixture.
    selected, used = [], set()
    for item in ranked:
        if item[3] in used:
            continue
        selected.append(item)
        used.add(item[3])
        if len(selected) >= max_details:
            break
    return selected


def capture(provider, client, *, capability, endpoint, key, event_id="",
            match_id=None, kickoff=None, tournament_id="", phase="live",
            run_scope=VERSION):
    """Exactly one provider HTTP -> one immutable snapshot, including failures."""
    run = ProviderFetchRun.objects.create(
        provider=provider, capability=capability, scope_key=run_scope,
        scope={"endpoint": endpoint}, status="running",
    )
    response = None
    try:
        response = client.get(endpoint)
        payload = response.payload
        status = response.status
        if status == 200:
            if capability == "fixtures":
                data = rows_from_live(payload)
                semantic, count = ("success" if isinstance(payload, (dict,list))
                                   else "empty", len(data))
            else:
                kind = next(k for c,k,_ in DETAILS if c == capability)
                semantic, count = classify(kind, payload)
        elif status in (401, 403):
            semantic, count = "forbidden", 0
        elif status == 429:
            semantic, count = "rate_limited", 0
        else:
            semantic, count = "error", 0

        raw = response.raw if response.raw else json.dumps(
            payload, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), default=str,
        ).encode("utf-8")
        snap = ProviderRawSnapshot.objects.create(
            provider=provider, fetch_run=run,
            capability=capability, phase=phase, endpoint=endpoint,
            request_key=key, request_params={},
            external_match_id=event_id,
            external_tournament_id=str(tournament_id or ""),
            source_event_time=kickoff, fetched_at=timezone.now(),
            http_status=status, semantic_status=semantic,
            payload=payload, payload_size_bytes=len(raw),
            content_sha256=hashlib.sha256(raw).hexdigest(),
            response_headers=response.headers or {},
            collector_version=VERSION, schema_version="raw_v1",
            metadata={
                "canonical_match_id": match_id,
                "resolution": "verified_safe_link" if match_id else "bulk_unlinked",
            },
        )
        ProviderSnapshotCapability.objects.create(
            snapshot=snap, capability=capability, semantic_status=semantic,
            item_count=count, metadata={"source": VERSION},
        )
        return status, count, quota_remaining(response.headers)
    finally:
        run.request_count = 1  # debit attempted HTTP, even on timeout
        run.finished_at = timezone.now()
        run.status = "success" if response and response.status == 200 else "partial"
        run.success_count = int(bool(response and response.status == 200))
        run.error_count = int(not bool(response and response.status == 200))
        run.save(update_fields=(
            "request_count", "finished_at", "status", "success_count", "error_count"
        ))


def run_bsd_live(*, provider, quota_left, now=None, client=None):
    """Cap live HTTP under the shared existing BSD daily ledger/flock."""
    now = now or timezone.now()
    if quota_left <= 0:
        return {"http": 0, "reason": "quota"}
    # Only local canonical verified LIVE, never guessed based on club names.
    possible = list(ProviderMatchLink.objects.filter(
        provider=provider, is_safe=True,
        match__status__iexact="live",
        match__start_timestamp__gte=now - timedelta(hours=5),
        match__start_timestamp__lte=now,
    ).select_related(
        "match", "match__home_team", "match__away_team"
    ).order_by("match__start_timestamp","match_id")[:1000])
    links = [link for link in possible if ensure_bsd_verified(link)]
    if not links:
        return {"http": 0, "reason": "no_verified_live"}

    paid = bsd_unlimited()
    cap = min(MAX_CYCLE_HTTP if paid else 3, quota_left)
    client = client or BSDClient()
    count, results, stop = 0, [], ""
    latest = ProviderRawSnapshot.objects.filter(
        provider=provider, capability="fixtures", phase="live",
        endpoint="/events/live/",
    ).order_by("-fetched_at").values_list("fetched_at", flat=True).first()
    board_interval = timedelta(minutes=2) if paid else BOARD_INTERVAL
    detail_interval = timedelta(minutes=5) if paid else DETAIL_INTERVAL
    if latest is None or latest < now - board_interval:
        status, size, remaining = capture(
            provider, client, capability="fixtures",
            endpoint="/events/live/", key="bsd:live:all",
        )
        count += 1
        results.append(("fixtures", size))
        if status != 200 or (
            not paid and remaining is not None and remaining <= 250
        ):
            return {"http": count, "reason": "provider_pause",
                    "saved": results}

    if count >= cap:
        return {"http": count, "reason": "cycle_cap", "saved": results}

    ids = [link.match_id for link in links]
    api = {}
    for o in RawMatchData.objects.filter(
        provider="api_football", match_id__in=ids,
        data_type__in=("statistics", "lineups", "event"),
    ).values("match_id","data_type","fetched_at","data"):
        api[(o["match_id"],o["data_type"])] = (o["fetched_at"],o["data"])
    cutoff = now - detail_interval
    recent = set(ProviderRawSnapshot.objects.filter(
        provider=provider, phase="live", fetched_at__gte=cutoff,
        capability__in=[x[0] for x in DETAILS],
        external_match_id__in=[str(l.external_match_id) for l in links],
    ).values_list("external_match_id", "capability"))
    for item in gap_candidates(
        links, api, recent, now=now, max_details=cap-count
    ):
        _, _, _, eid, capability, kind, link = item
        endpoint = f"/events/{eid}/{'player-stats' if kind == 'player_stats' else kind}/"
        status, size, remaining = capture(
            provider, client, capability=capability, endpoint=endpoint,
            key=f"bsd:live:{kind}:{eid}", event_id=eid,
            match_id=link.match_id, kickoff=link.source_kickoff,
            tournament_id=link.external_tournament_id,
        )
        count += 1
        results.append((kind, size))
        if status != 200 or (
            not paid and remaining is not None and remaining <= 250
        ):
            stop = "provider_pause"
            break
    return {"http": count, "reason": stop or "complete", "saved": results}
