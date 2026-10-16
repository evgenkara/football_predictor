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
