"""Offline Promiedos gamecenter statistics -> provider-labeled Match Center RAW.

Use only verified match identities and independently stored successful RAW.
The original snapshot remains immutable; projected RawMatchData is a cache,
not a claim that the source is API-Football.
"""
from __future__ import annotations

import re
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from football.models import Match, RawMatchData
from provider_data.models import (
    ProviderMatchLink, ProviderRawSnapshot, ProviderSnapshotCapability,
)

PROVIDER = "promiedos"
VERSION = "promiedos_statistics_bridge_v1"
ALIASES = {
    "ball possession": "Ball Possession",
    "possession": "Ball Possession",
    "posesion": "Ball Possession",
    "total shots": "Total Shots",
    "shots": "Total Shots",
    "tiros": "Total Shots",
    "shots on goal": "Shots on Goal",
    "shots on target": "Shots on Goal",
    "shots off goal": "Shots off Goal",
    "shots off target": "Shots off Goal",
    "blocked shots": "Blocked Shots",
    "corner kicks": "Corner Kicks",
    "corners": "Corner Kicks",
    "offside": "Offsides",
    "offsides": "Offsides",
    "fouls": "Fouls",
    "yellow cards": "Yellow Cards",
    "red cards": "Red Cards",
    "goalkeeper saves": "Goalkeeper Saves",
    "saves": "Goalkeeper Saves",
    "total passes": "Total passes",
    "passes accurate": "Passes accurate",
    "passes %": "Passes %",
    "expected goals": "Expected Goals",
    "xg": "Expected Goals",
}
NUMBER = re.compile(r"^\d{1,5}(?:[.,]\d{1,3})?%?$")


def _value(value):
    if type(value) is bool or value is None:
        return None
    text = str(value).strip()
    return text if NUMBER.fullmatch(text) else None


def normalize_gamecenter_statistics(payload, match):
    """Translate only explicitly named, unambiguous 2-sided statistics."""
    if not isinstance(payload, dict):
        return []
    game = payload.get("game")
    if not isinstance(game, dict):
        return []
    observations = game.get("statistics")
    if not isinstance(observations, list):
        return []
    home, away = {}, {}
    for row in observations:
        if not isinstance(row, dict):
            continue
        name = row.get("name") or row.get("type") or row.get("title")
        key = ALIASES.get(str(name or "").strip().casefold())
        values = row.get("values")
        if not key or not isinstance(values, list) or len(values) != 2:
            continue
        h, a = _value(values[0]), _value(values[1])
        if h is None or a is None:
            continue
        if key in home and (home[key], away[key]) != (h, a):
            # Conflicting semantics within one provider reply.
            home.pop(key, None)
            away.pop(key, None)
            continue
        home[key], away[key] = h, a
    if len(home) < 2:
        return []
    return [
        {
            "team": {"name": match.home_team.name},
            "statistics": [{"type": k, "value": v} for k, v in home.items()],
        },
        {
            "team": {"name": match.away_team.name},
            "statistics": [{"type": k, "value": v} for k, v in away.items()],
        },
    ]


def project_gamecenter_statistics(now=None, *, limit=250, match_ids=None):
    """One bounded DB-only pass. Returns (eligible, updated, skipped)."""
    now = now or timezone.now()
    if not 1 <= limit <= 500:
        raise ValueError("Invalid match cap")
    allowed_ids = None if match_ids is None else set(match_ids)
    if allowed_ids is not None and (not allowed_ids or
            len(allowed_ids) > 100 or
            any(type(pk) is not int or pk <= 0 for pk in allowed_ids)):
        raise ValueError("Invalid targeted match IDs")
    links_qs = ProviderMatchLink.objects.filter(
        provider__slug=PROVIDER,
        provider__is_enabled=True,
        is_safe=True, is_verified=True,
        match__status__in=("live", "finished"),
        match__start_timestamp__gte=now - timedelta(hours=30),
        match__start_timestamp__lte=now,
    )
    if allowed_ids is not None:
        links_qs = links_qs.filter(match_id__in=allowed_ids)
    links = list(
        links_qs.select_related(
            "match", "match__home_team", "match__away_team",
        ).order_by("-match__start_timestamp", "pk")[:limit]
    )
    if not links:
        return 0, 0, 0

    provider_id = links[0].provider_id
    external_ids = {x.external_match_id for x in links}
    snapshots = ProviderRawSnapshot.objects.filter(
        provider_id=provider_id,
        external_match_id__in=external_ids,
        endpoint__startswith="/gamecenter/",
        capability="team_match_stats",
        semantic_status="success",
        fetched_at__lte=now,
        fetched_at__gte=now - timedelta(hours=30),
    ).order_by("external_match_id", "-fetched_at", "-pk")
    latest = {}
    for snapshot in snapshots:
        latest.setdefault(snapshot.external_match_id, snapshot)

    candidates = []
    for link in links:
        snapshot = latest.get(link.external_match_id)
        if snapshot is None:
            continue
        match = link.match
        if (
            link.source_kickoff is None
            or abs((match.start_timestamp - link.source_kickoff).total_seconds()) > 300
            or snapshot.endpoint != f"/gamecenter/{link.external_match_id}"
            or snapshot.metadata.get("canonical_match_id") not in (None, match.pk)
            or (match.status == "live"
                and snapshot.fetched_at < now - timedelta(minutes=12))
        ):
            continue
        candidates.append((link, snapshot))
    if not candidates:
        return 0, 0, 0
    caps = set(
        ProviderSnapshotCapability.objects.filter(
            snapshot_id__in=[snap.pk for _, snap in candidates],
            capability="team_match_stats",
            semantic_status="success",
            item_count__gte=4,
        ).values_list("snapshot_id", flat=True)
    )
    updated, skipped = 0, 0
    for link, snapshot in candidates:
        if snapshot.pk not in caps:
            skipped += 1
            continue
        rows = normalize_gamecenter_statistics(snapshot.payload, link.match)
        if not rows:
            skipped += 1
            continue
        data = {
            "response": rows,
            "_source": {
                "provider": PROVIDER,
                "snapshot_id": snapshot.pk,
                "external_match_id": link.external_match_id,
                "snapshot_fetched_at": snapshot.fetched_at.isoformat(),
                "normalizer": VERSION,
            },
        }
        with transaction.atomic():
            match = Match.objects.select_for_update().get(pk=link.match_id)
            if match.status not in ("live", "finished"):
                skipped += 1
                continue
            if match.status == "live" and snapshot.fetched_at < timezone.now() - timedelta(minutes=12):
                skipped += 1
                continue
            existing = RawMatchData.objects.filter(
                match=match, provider=PROVIDER, data_type="statistics",
            ).first()
            if existing and (
                (existing.data or {}).get("_source", {}).get("snapshot_id") == snapshot.pk
                or existing.data.get("_source", {}).get("snapshot_fetched_at", "")
                > snapshot.fetched_at.isoformat()
            ):
                skipped += 1
                continue
            RawMatchData.objects.update_or_create(
                match=match, provider=PROVIDER, data_type="statistics",
                defaults={"data": data},
            )
            updated += 1
    return len(candidates), updated, skipped
