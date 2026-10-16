"""Materialize native player identities from verified data ALREADY on the VPS.

Two legacy v5 sources: confirmed API-Football club registrations in
Team.raw_data and the canonical API-Football RawMatchData XI/ratings. The
source is explicit (NOT a fabricated provider archive receipt). HTTP=0.
Player cards are biographical evidence, not inferred seasonal statistics.
"""
from __future__ import annotations

import hashlib
import json
from datetime import timedelta

from django.utils import timezone
from django.utils.dateparse import parse_datetime

from football.models import ExternalTeamId, Match, RawMatchData, Team
from provider_data.product_models import ProviderProductEntity

SYNCED_ROSTER_ENDPOINT = "product_sync/api_football_current_squad"
SYNCED_FIXTURE_ENDPOINT = "product_sync/api_football_match_detail"


def _positive(value):
    return str(value).isdigit() and int(value) > 0 and type(value) is not bool


def _card(player):
    if not isinstance(player, dict) or not _positive(player.get("id")):
        return None
    name = player.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 160:
        return None
    return {key: val for key, val in player.items()
            if key in {"id", "name", "firstname", "lastname", "photo",
                       "number", "pos", "position", "nationality",
                       "age", "birth", "height", "weight"}}


def _digest(data):
    return hashlib.sha256(json.dumps(
        data, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), default=str,
    ).encode("utf-8")).hexdigest()


def _save(native_id, endpoint, data, observed, pointer, source_id):
    """Keep at most one newest evidence card per source+native player ID.

    source_receipt_id=0 honestly indicates v5 canonical source, not a raw
    archive receipt. No cross-provider identity inference is performed.
    """
    key = _digest(["product_sync_verified_player_card_v1", endpoint, native_id])
    defaults = dict(
        provider_slug="api_football", entity_type="player",
        external_id=str(native_id), source_endpoint=endpoint,
        source_pointer=pointer[:255],
        source_observation_id=source_id,
        source_receipt_id=0,
        observed_at=observed,
        raw_sha256=_digest(data),
        data=data, canonical_model="", canonical_id=None,
    )
    from django.db import transaction
    with transaction.atomic():
        existing = (ProviderProductEntity.objects.select_for_update()
                    .filter(identity_hash=key).first())
        if existing:
            if existing.observed_at >= observed:
                return False
            for field, value in defaults.items():
                setattr(existing, field, value)
            existing.save(update_fields=list(defaults) + ["updated_at"])
        else:
            ProviderProductEntity.objects.create(identity_hash=key, **defaults)
    return True


def _iter_roster_cards(*, now):
    identity = dict(ExternalTeamId.objects.filter(
        provider="api_football",
    ).values_list("team_id", "external_id"))
    # A stale roster is still evidence of a historical player identity, not
    # proof that the player remains registered at the club today.
    for team_id, raw in Team.objects.values_list("pk", "raw_data").iterator(
        chunk_size=200
    ):
        native = identity.get(team_id)
        roster = (raw.get("api_football_current_squad") or {}) if isinstance(raw, dict) else {}
        if (not _positive(native) or not isinstance(roster, dict)
                or str(roster.get("team_api_id") or "") != str(native)
                or not isinstance(roster.get("players"), list)):
            continue
        stamp = parse_datetime(str(roster.get("captured_at") or ""))
        if (stamp is None or timezone.is_naive(stamp)
                or stamp > now or stamp < now - timedelta(days=730)):
            continue
        for i, person in enumerate(roster["players"][:150]):
            p = _card(person)
            if p is not None:
                yield (str(p["id"]), SYNCED_ROSTER_ENDPOINT, p, stamp,
                       f"/team/{team_id}/raw_data/api_football_current_squad/players/{i}",
                       team_id)


def _iter_fixture_cards(*, now):
    # Canonical fixture source is explicitly API-Football and must be tied to
    # BOTH teams' independently verified API-Football team IDs. Do not use
    # league/team name similarity or other provider-native identifiers.
    active = Match.objects.filter(
        start_timestamp__gte=now - timedelta(days=550),
        start_timestamp__lte=now + timedelta(days=2),
    ).values_list("pk", "home_team_id", "away_team_id")
    match_teams = {pk: (home, away) for pk, home, away in active.iterator(chunk_size=1000)}
    if not match_teams:
        return
    all_team_ids = {tid for pair in match_teams.values() for tid in pair}
    native_teams = dict(ExternalTeamId.objects.filter(
        provider="api_football", team_id__in=all_team_ids,
    ).values_list("team_id", "external_id"))

    for raw in (RawMatchData.objects.filter(
        provider="api_football",
        data_type__in=("lineups", "players"),
        match_id__in=match_teams,
    ).order_by("-fetched_at", "-pk")
        .values("pk", "match_id", "data_type", "data", "fetched_at")
        .iterator(chunk_size=100)):
        match_id = raw["match_id"]
        pair = match_teams[match_id]
        valid = {str(native_teams[t]) for t in pair if t in native_teams}
        response = raw["data"].get("response") if isinstance(raw["data"], dict) else None
        stamp = raw["fetched_at"]
        if (not isinstance(response, list) or stamp is None
                or stamp > now or len(valid) != 2):
            continue
        for side, team_row in enumerate(response):
            if not isinstance(team_row, dict):
                continue
            source_team = team_row.get("team")
            if (not isinstance(source_team, dict)
                    or str(source_team.get("id") or "") not in valid):
                continue
            if raw["data_type"] == "lineups":
                players = (
                    (group, idx, item)
                    for group in ("startXI", "substitutes")
                    for idx, item in enumerate(team_row.get(group) or [])
                )
            else:
                players = (
                    ("players", idx, item)
                    for idx, item in enumerate(team_row.get("players") or [])
                )
            for group, i, item in players:
                if not isinstance(item, dict):
                    continue
                p = _card(item.get("player"))
                if p is None:
                    continue
                if raw["data_type"] == "players":
                    stats = item.get("statistics") or []
                    games = stats[0].get("games") if (
                        isinstance(stats, list) and stats
                        and isinstance(stats[0], dict)
                    ) else None
                    if isinstance(games, dict):
                        p["number"] = p.get("number") or games.get("number")
                        p["position"] = p.get("position") or games.get("position")
                yield (str(p["id"]), SYNCED_FIXTURE_ENDPOINT, p, stamp,
                       f"/match/{match_id}/raw/{raw['pk']}/response/{side}/{group}/{i}",
                       raw["pk"])


def backfill_synced_player_cards(*, apply=False):
    now = timezone.now()
    counts = {"roster_cards": 0, "fixture_cards": 0, "written": 0}
    for key, source in (
        ("roster_cards", _iter_roster_cards(now=now)),
        ("fixture_cards", _iter_fixture_cards(now=now)),
    ):
        for pid, endpoint, person, stamp, pointer, original_id in source:
            counts[key] += 1
            if apply and _save(pid, endpoint, person, stamp, pointer, original_id):
                counts["written"] += 1
    counts["http"] = 0
    return counts
