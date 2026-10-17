"""Lossless, queryable JSONB entity index over immutable HTTP receipts.

An entity observation always retains the COMPLETE original source object.
Unknown keys are kept verbatim; new API fields never need migrations.
This is a read/projection layer, not canonical identity resolution.
"""
from __future__ import annotations

import re

from provider_data.archive_models import ProviderArchiveEntityObservation


BSD_ROOTS = {
    "leagues": "league",
    "teams": "team",
    "players": "player",
    "events": "match",
    "managers": "manager",
    "referees": "referee",
    "venues": "venue",
    "predictions": "prediction",
    "transfers": "transfer",
    "tv-channels": "tv_channel",
    "broadcasts": "broadcast",
    "social": "social",
}


def _valid_id(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _item_id(obj, *names):
    if not isinstance(obj, dict):
        return None
    for name in names:
        if _valid_id(obj.get(name)):
            return str(obj[name])
    return None


# A fixture detail API reply has no fixture.id inside its individual rows.
# The exact fixture ID is in the recorded request parameter. Index the WHOLE
# response once per receipt, so events, statistics, lineups and player ratings
# can travel through source-native Product Sync without dropping any rows.
API_FIXTURE_DETAIL_KINDS = {
    "/fixtures/events": "match_event",
    "/fixtures/statistics": "match_statistics",
    "/fixtures/lineups": "match_lineups",
    "/fixtures/players": "match_players",
}



def fixture_player_cards(receipt, payload):
    """Yield minimal native player cards from one saved fixture detail response.

    Each card is evidence of an actual API-Football player ID, NOT a
    synthesized season career or a cross-provider player identity. The
    calling exporter enforces the canonical fixture season/verification gate.
    """
    if receipt.provider.slug != "api_football" or receipt.endpoint not in (
        "/fixtures/lineups", "/fixtures/players",
    ):
        return
    params = receipt.params if isinstance(receipt.params, dict) else {}
    fixture = params.get("fixture")
    if not str(fixture or "").isdigit() or int(fixture) <= 0:
        return
    if not isinstance(payload, dict):
        return
    response = payload.get("response")
    if not isinstance(response, list):
        return

    seen = set()
    for i, team_row in enumerate(response):
        if not isinstance(team_row, dict):
            continue
        team = team_row.get("team")
        if not isinstance(team, dict) or not _valid_id(team.get("id")):
            continue
        if receipt.endpoint == "/fixtures/lineups":
            sources = (
                (group, j, item)
                for group in ("startXI", "substitutes")
                for j, item in enumerate(team_row.get(group) or [])
            )
        else:
            sources = (
                ("players", j, item)
                for j, item in enumerate(team_row.get("players") or [])
            )
        for group, j, item in sources:
            if not isinstance(item, dict):
                continue
            player = item.get("player")
            pid = _item_id(player, "id")
            if (not pid or not isinstance(player.get("name"), str)
                    or not player["name"].strip() or len(player["name"]) > 160):
                continue
            # One native player per fixture receipt, even if duplicated in
            # different lists. Store only source assertions, no derived stats.
            if pid in seen:
                continue
            seen.add(pid)
            data = dict(item)
            data["fixture_id"] = int(fixture)
            pointer = f"/response/{i}/{group}/{j}"
            yield pid, data, pointer


def project_fixture_player_cards(observation):
    """Offline reproject from an ALREADY indexed match-detail observation.

    Do not reopen compressed RAW, request API, or modify canonical football
    data. Safe to rerun thanks to observation uniqueness constraint.
    """
    if observation.entity_type not in ("match_lineups", "match_players"):
        return 0
    data = observation.data
    if (not isinstance(data, dict)
            or str(data.get("fixture_id") or "") != observation.external_id
            or str((observation.receipt.params or {}).get("fixture") or "")
            != observation.external_id):
        return 0
    objects = [
        ProviderArchiveEntityObservation(
            provider_id=observation.provider_id,
            receipt_id=observation.receipt_id,
            entity_type="player", external_id=pid,
            source_pointer=pointer,
            observed_at=observation.observed_at,
            data=card,
        )
        for pid, card, pointer
        in fixture_player_cards(observation.receipt, data)
    ]
    if objects:
        ProviderArchiveEntityObservation.objects.bulk_create(
            objects, batch_size=200, ignore_conflicts=True,
        )
    return len(objects)



def project_team_squad_player_cards(observation):
    """Backfill native player rows missing from old saved /players/squads indexes.

    Source team ID must match the exact saved row owner. Uses the same
    source-pointer layout as the current online archive projector.
    """
    if (observation.entity_type != "team_squad"
            or observation.receipt.endpoint != "/players/squads"
            or observation.provider.slug != "api_football"):
        return 0
    data = observation.data
    team = data.get("team") if isinstance(data, dict) else None
    if (not isinstance(team, dict)
            or not _valid_id(team.get("id"))
            or str(team["id"]) != observation.external_id):
        return 0
    players = data.get("players")
    if not isinstance(players, list):
        return 0
    items, seen = [], set()
    for idx, person in enumerate(players):
        pid = _item_id(person, "id")
        if (not pid or not isinstance(person.get("name"), str)
                or not person["name"].strip() or len(person["name"]) > 160
                or pid in seen):
            continue
        seen.add(pid)
        items.append(ProviderArchiveEntityObservation(
            provider_id=observation.provider_id,
            receipt_id=observation.receipt_id,
            entity_type="player", external_id=pid,
            source_pointer=observation.source_pointer + f"/players/{idx}",
            observed_at=observation.observed_at,
            data=person,
        ))
    if items:
        ProviderArchiveEntityObservation.objects.bulk_create(
            items, batch_size=200, ignore_conflicts=True,
        )
    return len(items)


def project_archive_entities(receipt, payload):
    """Append searchable objects, keeping their full JSON and source paths."""
    if not isinstance(payload, (dict, list)):
        return 0
    ep = receipt.endpoint
    provider = receipt.provider.slug
    entries = []
    emitted = set()

    def add(kind, native_id, obj, pointer):
        if not native_id or not isinstance(obj, dict):
            return
        key = (kind, str(native_id), pointer)
        if key in emitted:
            return
        emitted.add(key)
        entries.append(ProviderArchiveEntityObservation(
            provider=receipt.provider, receipt=receipt,
            entity_type=kind, external_id=str(native_id),
            source_pointer=pointer, observed_at=receipt.observed_at,
            data=obj,
        ))

    if provider == "api_football":
        # These responses are scoped by the requested player ID, not by an
        # embedded player object. Preserve the *complete* provider response
        # as one source-native observation, instead of overwriting one team
        # or trophy with another during Product Sync.
        if (ep in ("/players/teams", "/trophies")
                and isinstance(payload, dict) and not payload.get("errors")):
            params = receipt.params if isinstance(receipt.params, dict) else {}
            pid = params.get("player")
            echoed = payload.get("parameters")
            if (isinstance(echoed, dict) and echoed.get("player") is not None
                    and str(echoed["player"]) != str(pid)):
                pid = None
            items = payload.get("response")
            if (_valid_id(pid) or (isinstance(pid, str) and pid.isdigit()
                                  and int(pid) > 0)):
                if isinstance(items, list) and all(isinstance(x, dict) for x in items):
                    kind, key = (
                        ("player_team_history", "teams") if ep == "/players/teams"
                        else ("player_trophies", "trophies")
                    )
                    add(kind, str(pid), {
                        "player_id": int(pid), key: items,
                    }, "/response")
        detail_kind = API_FIXTURE_DETAIL_KINDS.get(ep)
        if detail_kind and isinstance(payload, dict):
            # Strictly the native ID captured at request time; never infer
            # the fixture from team names or a response row.
            fixture_id = receipt.params.get("fixture") if isinstance(receipt.params, dict) else None
            response = payload.get("response")
            if (str(fixture_id or "").isdigit() and int(fixture_id) > 0
                    and isinstance(response, list) and response):
                add(detail_kind, str(int(fixture_id)), {
                    "fixture_id": int(fixture_id), "response": response,
                }, "/response")
        if ep in ("/fixtures/lineups", "/fixtures/players"):
            for pid, card, pointer in fixture_player_cards(receipt, payload):
                add("player", pid, card, pointer)
        rows = payload.get("response") if isinstance(payload, dict) else payload
        rows = rows if isinstance(rows, list) else [rows]
        for i, row in enumerate(rows):
            if not isinstance(row, dict):
                continue
            p = f"/response/{i}"
            if ep == "/leagues":
                league = row.get("league")
                add("league", _item_id(league, "id"), row, p)
            elif ep == "/teams":
                team = row.get("team")
                venue = row.get("venue")
                add("team", _item_id(team, "id"), row, p)
                add("venue", _item_id(venue, "id"), venue, p + "/venue")
            elif ep.startswith("/fixtures"):
                fixture = row.get("fixture")
                add("match", _item_id(fixture, "id"), row, p)
            elif ep in ("/players", "/players/profiles",
                        "/players/topscorers", "/players/topassists",
                        "/players/topyellowcards", "/players/topredcards"):
                player = row.get("player")
                add("player", _item_id(player, "id"), row, p)
            elif ep == "/players/squads":
                team = row.get("team")
                add("team_squad", _item_id(team, "id"), row, p)
                for j, player in enumerate(row.get("players") or []):
                    add("player", _item_id(player, "id"), player,
                        p + f"/players/{j}")
            elif ep == "/coachs":
                add("coach", _item_id(row, "id"), row, p)
            elif ep == "/referees":
                add("referee", _item_id(row, "id"), row, p)
            elif ep == "/venues":
                add("venue", _item_id(row, "id"), row, p)
            elif ep == "/transfers":
                player = row.get("player")
                add("transfer_history", _item_id(player, "id"), row, p)
            elif ep == "/sidelined":
                person = row.get("player") or row.get("coach")
                add("sidelined", _item_id(person, "id"), row, p)
            elif ep == "/injuries":
                person = row.get("player")
                add("injury", _item_id(person, "id"), row, p)
            elif ep.startswith("/odds"):
                fixture = row.get("fixture")
                if isinstance(fixture, dict):
                    fid = _item_id(fixture, "id")
                elif _valid_id(fixture):
                    fid = str(fixture)
                else:
                    fid = None
                add("odds", fid, row, p)
            elif ep == "/predictions":
                fixture = row.get("fixture")
                add("prediction", _item_id(fixture, "id"), row, p)
    elif provider == "bsd_football":
        path = ep.lstrip("/").split("/")
        root = path[0] if path else ""
        kind = BSD_ROOTS.get(root)
        if kind:
            if isinstance(payload, dict) and isinstance(payload.get("results"), list):
                rows = payload["results"]
            elif isinstance(payload, list):
                rows = payload
            else:
                rows = [payload]
            for i, row in enumerate(rows):
                if not isinstance(row, dict):
                    continue
                if len(path) >= 2 and path[1].isdigit():
                    # /teams/755/squad/ contains player IDs in its rows;
                    # the resource owner is team 755, NOT the player.
                    rid = path[1]
                    row_kind = (
                        kind + "_" + path[2]
                        if len(path) >= 3 and path[2]
                        else kind
                    )[:40]
                else:
                    rid = _item_id(row, "id", "event_id",
                                   f"{kind}_id", "player_id")
                    row_kind = kind
                add(row_kind, rid, row, f"/results/{i}")

    if entries:
        ProviderArchiveEntityObservation.objects.bulk_create(
            entries, batch_size=250, ignore_conflicts=True,
        )
    return len(entries)
