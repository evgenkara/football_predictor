"""Offline projection of verified normalized provider observations into product RAW.

No provider HTTP and no new schema: stage only an independently observed,
match-verified and time-bounded statistics/lineup record. Events require a
separate explicit normalized-event contract and are deliberately excluded.
"""
from __future__ import annotations

import re
from collections import Counter
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from football.models import Match, RawMatchData
from provider_data.models import (
    ProviderMatchLink,
    ProviderMatchLineupObservation,
    ProviderMatchStatisticsObservation,
    ProviderLineupPlayerObservation,
)

VERSION = "verified_multisource_match_center_v1"
SLUG = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
STAT_KEYS = {
    "home_shots": "Total Shots",
    "home_shots_on_goal": "Shots on Goal",
    "home_shots_off_goal": "Shots off Goal",
    "home_blocked_shots": "Blocked Shots",
    "home_possession": "Ball Possession",
    "home_corners": "Corner Kicks",
    "home_offsides": "Offsides",
    "home_fouls": "Fouls",
    "home_yellow_cards": "Yellow Cards",
    "home_red_cards": "Red Cards",
    "home_goalkeeper_saves": "Goalkeeper Saves",
    "home_passes": "Total passes",
    "home_passes_accurate": "Passes accurate",
    "home_xg": "Expected Goals",
}
# No extrapolation: unsupported fields (shots inside/outside, player stats,
# event times, formations inferred from positions) stay unavailable.

def _number(value):
    if type(value) not in (float, int) or not 0 <= value <= 100000:
        return None
    return value


def statistics_rows(observation, match):
    stats = observation.stats if isinstance(observation.stats, dict) else {}
    conflicts = observation.conflicts if isinstance(observation.conflicts, dict) else {}
    sides = ({}, {})
    for home_key, metric in STAT_KEYS.items():
        away_key = "away_" + home_key.removeprefix("home_")
        if home_key in conflicts or away_key in conflicts:
            continue
        h, a = _number(stats.get(home_key)), _number(stats.get(away_key))
        if h is None or a is None:
            continue
        if home_key == "home_possession" and (h > 100 or a > 100):
            continue
        if home_key == "home_xg" and (h > 50 or a > 50):
            continue
        if home_key in ("home_yellow_cards", "home_red_cards") and (h > 30 or a > 30):
            continue
        def display(x):
            if home_key == "home_possession":
                return f"{x:g}%"
            return int(x) if float(x).is_integer() else x
        sides[0][metric] = display(h)
        sides[1][metric] = display(a)
    if len(sides[0]) < 2:
        return []
    return [
        {"team": {"name": team.name}, "statistics": [
            {"type": key, "value": val} for key, val in fields.items()
        ]}
        for team, fields in zip((match.home_team, match.away_team), sides)
    ]


def lineup_rows(observation, match):
    players = list(ProviderLineupPlayerObservation.objects.filter(
        lineup=observation, match=match, provider=observation.provider,
        external_match_id=observation.external_match_id,
    ).order_by("side", "row_index", "pk"))
    result = []
    for side, team, formation in (
        ("home", match.home_team, observation.home_formation),
        ("away", match.away_team, observation.away_formation),
    ):
        group = [p for p in players if p.side == side]
        starts = [p for p in group if p.starter]
        # No phantom XI: incomplete/ambiguous side cannot be promoted.
        if len(starts) < 7 or len(starts) > 11 or len({p.row_index for p in group}) != len(group):
            return []
        if any(not p.player_name.strip() for p in group):
            return []
        def player(p):
            # Native player ID is not an API-Football photo identifier.
            return {"player": {
                "id": None,
                "name": p.player_name,
                "number": p.shirt_number or None,
                "pos": p.lineup_position or p.position_group or "",
                "grid": "",  # no invented pitch coordinates
            }}
        result.append({
            "team": {"name": team.name},
            "formation": formation,
            "coach": {"name": ""},
            "startXI": [player(p) for p in starts],
            "substitutes": [player(p) for p in group if not p.starter],
        })
    return result


def _allowed(observation, now):
    s = observation.snapshot
    m = observation.match
    if (
        observation.provider_id != s.provider_id
        or observation.match_id != m.pk
        or observation.external_match_id != s.external_match_id
        or not SLUG.fullmatch(observation.provider.slug)
        or observation.provider.slug in ("api_football", "promiedos")
        or not observation.provider.is_enabled
        or s.semantic_status != "success"
        or timezone.is_naive(s.fetched_at)
        or s.fetched_at > now
        or s.fetched_at < now - timedelta(hours=48)
        or m.status not in ("live", "finished")
        or not now - timedelta(hours=30) <= m.start_timestamp <= now
        or (m.status == "live" and s.fetched_at < now - timedelta(minutes=12))
    ):
        return False
    return ProviderMatchLink.objects.filter(
        provider_id=observation.provider_id, match_id=m.pk,
        external_match_id=observation.external_match_id,
        is_safe=True, is_verified=True,
        source_kickoff__gte=m.start_timestamp - timedelta(minutes=5),
        source_kickoff__lte=m.start_timestamp + timedelta(minutes=5),
    ).exists()


def project_multisource_details(*, now=None, limit=200, apply=False, match_ids=None):
    """Return per-provider counts; preview never writes. No network."""
    now = now or timezone.now()
    if not 1 <= limit <= 500:
        raise ValueError("limit must be 1..500")
    allowed_ids = None if match_ids is None else set(match_ids)
    if allowed_ids is not None and (not allowed_ids or
            len(allowed_ids) > 100 or
            any(type(pk) is not int or pk <= 0 for pk in allowed_ids)):
        raise ValueError("Invalid targeted match IDs")
    rows = []
    for model, kind in (
        (ProviderMatchStatisticsObservation, "statistics"),
        (ProviderMatchLineupObservation, "lineups"),
    ):
        candidates = model.objects.filter(
            match__start_timestamp__gte=now - timedelta(hours=30),
            match__start_timestamp__lte=now,
            snapshot__fetched_at__gte=now - timedelta(hours=48),
            snapshot__fetched_at__lte=now,
        )
        if allowed_ids is not None:
            candidates = candidates.filter(match_id__in=allowed_ids)
        rows.extend((kind, o) for o in candidates.select_related(
            "provider", "snapshot", "match", "match__home_team", "match__away_team",
        ).order_by("-snapshot__fetched_at", "-pk")[:limit])
    # Deterministic latest snapshot per (provider, match, capability).
    seen, counters = set(), Counter()
    for kind, obj in sorted(rows, key=lambda row: (row[1].snapshot.fetched_at, row[1].pk), reverse=True):
        label = f"{obj.provider.slug}.{kind}"
        key = (obj.provider_id, obj.match_id, kind)
        if key in seen:
            continue
        seen.add(key)
        counters[f"{label}.seen"] += 1
        if not _allowed(obj, now):
            counters[f"{label}.blocked"] += 1
            continue
        response = statistics_rows(obj, obj.match) if kind == "statistics" else lineup_rows(obj, obj.match)
        if not response:
            counters[f"{label}.empty"] += 1
            continue
        counters[f"{label}.eligible"] += 1
        if not apply:
            continue
        stamp = obj.snapshot.fetched_at.isoformat()
        envelope = {
            "response": response,
            "_source": {
                "provider": obj.provider.slug,
                "external_match_id": obj.external_match_id,
                "snapshot_id": obj.snapshot_id,
                "snapshot_fetched_at": stamp,
                "normalizer": VERSION,
                "source_normalizer": obj.normalization_version,
            },
        }
        with transaction.atomic():
            # Revalidate link after acquiring match lock.
            locked = Match.objects.select_for_update().get(pk=obj.match_id)
            obj.match = locked
            if not _allowed(obj, timezone.now()):
                counters[f"{label}.race_blocked"] += 1
                continue
            prior = RawMatchData.objects.filter(
                match=locked, provider=obj.provider.slug, data_type=kind,
            ).first()
            old_meta = (prior.data or {}).get("_source", {}) if prior and isinstance(prior.data, dict) else {}
            if prior and (
                old_meta.get("snapshot_id") == obj.snapshot_id
                or old_meta.get("snapshot_fetched_at", "") > stamp
            ):
                counters[f"{label}.unchanged"] += 1
                continue
            RawMatchData.objects.update_or_create(
                match=locked, provider=obj.provider.slug, data_type=kind,
                defaults={"data": envelope},
            )
            counters[f"{label}.updated"] += 1
    return dict(sorted(counters.items()))
