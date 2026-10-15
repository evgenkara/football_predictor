"""Safe public projections of already-delivered API-Football player/club data.

Provider-native ID namespaces never cross. This service NEVER performs HTTP,
writes to PostgreSQL, treats an old injury as current, or turns provider raw
history into a model feature. All output is whitelisted display fields.
"""
from __future__ import annotations

from django.urls import reverse

from football.models import ExternalTeamId
from provider_data.product_models import ProviderProductEntity


SOURCE = "API-Football"


def _text(value, limit=160):
    return value.strip()[:limit] if isinstance(value, str) else ""


def _native(obj, native_id):
    return isinstance(obj, dict) and str(obj.get("id") or "") == str(native_id)


def _numbers(value):
    return value if type(value) is int and 0 <= value <= 10000 else None


def _source_player(row, native_id):
    if not isinstance(row.data, dict):
        return None
    p = row.data.get("player")
    return p if _native(p, native_id) else None


def _player_rows(pid, kind, endpoints):
    return (ProviderProductEntity.objects.filter(
        provider_slug="api_football", entity_type=kind,
        external_id=str(pid), source_endpoint__in=endpoints,
    ).order_by("-observed_at", "-source_observation_id"))


def player_url(native_id):
    if not str(native_id).isdigit() or int(native_id) <= 0:
        return None
    return reverse("web:native-player", kwargs={"player_id": int(native_id)})


def published_player_ids(ids):
    """Batch-validate exact provider-native players before making links."""
    native_ids = {str(v) for v in ids if str(v).isdigit() and int(v) > 0}
    if not native_ids:
        return set()
    found = set()
    for row in (ProviderProductEntity.objects.filter(
        provider_slug="api_football", entity_type="player",
        source_endpoint__in=("/players/profiles", "/players"),
        external_id__in=native_ids,
    ).only("external_id", "data").iterator(chunk_size=100)):
        if _source_player(row, row.external_id) and _text(row.data["player"].get("name")):
            found.add(row.external_id)
    return found


def player_profile(native_id):
    """Exact source-native ID, latest profile and distinct season statistics."""
    if type(native_id) is not int or native_id <= 0:
        return None
    native = str(native_id)
    rows = list(_player_rows(
        native, "player", ("/players/profiles", "/players"),
    )[:60])
    profile = None
    observed = None
    for row in rows:
        p = _source_player(row, native)
        if p and _text(p.get("name")) and (
            profile is None or (
                row.source_endpoint == "/players/profiles" and
                profile["profile_source"] != "/players/profiles"
            )
        ):
            profile = {
                "id": native_id, "name": _text(p.get("name")),
                "firstname": _text(p.get("firstname")),
                "lastname": _text(p.get("lastname")),
                "nationality": _text(p.get("nationality")),
                "age": _numbers(p.get("age")),
                "height": _text(p.get("height"), 32),
                "weight": _text(p.get("weight"), 32),
                "birth_date": _text((p.get("birth") or {}).get("date")
                                    if isinstance(p.get("birth"), dict) else "", 20),
                "profile_source": row.source_endpoint,
            }
            observed = row.observed_at
    if profile is None:
        return None
    profile.pop("profile_source", None)
    stats = []
    seen = set()
    for row in rows:
        if row.source_endpoint != "/players" or not _source_player(row, native):
            continue
        for stat in row.data.get("statistics") or []:
            if not isinstance(stat, dict):
                continue
            team, league = stat.get("team"), stat.get("league")
            games = stat.get("games") or {}
            goals = stat.get("goals") or {}
            cards = stat.get("cards") or {}
            if not isinstance(team, dict) or not isinstance(league, dict):
                continue
            if not isinstance(games, dict) or not isinstance(goals, dict):
                continue
            season = league.get("season")
            key = (str(league.get("id")), str(season), str(team.get("id")))
            if key in seen:
                continue
            if not _text(team.get("name")) or not _text(league.get("name")):
                continue
            seen.add(key)
            stats.append({
                "team": _text(team.get("name")),
                "league": _text(league.get("name")),
                "season": season if type(season) is int else None,
                "appearances": _numbers(games.get("appearences")),
                "minutes": _numbers(games.get("minutes")),
                "goals": _numbers(goals.get("total")),
                "assists": _numbers(goals.get("assists")),
                "yellow_cards": _numbers(cards.get("yellow")) if isinstance(cards, dict) else None,
            })
            if len(stats) >= 16:
                break
        if len(stats) >= 16:
            break

    return {
        "player": profile,
        "statistics": stats,
        "transfers": player_transfers(native_id),
        "injury_reports": player_injury_reports(native_id),
        "source": SOURCE,
        "observed_at": observed,
    }


def player_transfers(native_id, *, team_native_id=None, limit=12):
    if type(native_id) is not int or native_id <= 0:
        return []
    result = []
    seen = set()
    for row in _player_rows(native_id, "transfer_history", ("/transfers",))[:10]:
        if not _source_player(row, native_id):
            continue
        for event in row.data.get("transfers") or []:
            if not isinstance(event, dict):
                continue
            teams = event.get("teams") or {}
            if not isinstance(teams, dict):
                continue
            origin, dest = teams.get("out"), teams.get("in")
            if not isinstance(origin, dict) or not isinstance(dest, dict):
                continue
            if team_native_id is not None and not any(
                _native(t, team_native_id) for t in (origin, dest)
            ):
                continue
            when = _text(event.get("date"), 20)
            if not when or not _text(origin.get("name")) or not _text(dest.get("name")):
                continue
            key = (when, str(origin.get("id")), str(dest.get("id")))
            if key in seen:
                continue
            seen.add(key)
            result.append({
                "date": when, "from_team": _text(origin.get("name")),
                "to_team": _text(dest.get("name")),
                "type": _text(event.get("type"), 80),
                "source": SOURCE,
            })
    result.sort(key=lambda x: x["date"], reverse=True)
    return result[:limit]


def player_injury_reports(native_id, *, team_native_id=None, limit=10):
    if type(native_id) is not int or native_id <= 0:
        return []
    result = []
    seen = set()
    for row in _player_rows(native_id, "injury", ("/injuries",))[:60]:
        if not _source_player(row, native_id):
            continue
        team = row.data.get("team")
        if team_native_id is not None and not _native(team, team_native_id):
            continue
        fixture = row.data.get("fixture")
        fixture = fixture if isinstance(fixture, dict) else {}
        when = _text(fixture.get("date"), 35)
        key = (str(fixture.get("id")), when, _text(row.data.get("reason")))
        if key in seen:
            continue
        seen.add(key)
        result.append({
            "date": when or row.observed_at.date().isoformat(),
            "reason": _text(row.data.get("reason")),
            "type": _text(row.data.get("type")),
            "team": _text(team.get("name")) if isinstance(team, dict) else "",
            "source": SOURCE,
        })
        if len(result) >= limit:
            break
    return result


def team_native_activity(team, squad, squad_source):
    """Coach + historical roster activity, never cross provider ID namespaces."""
    native_id = ExternalTeamId.objects.filter(
        team_id=team.pk, provider="api_football",
    ).values_list("external_id", flat=True).first()
    if not native_id or not str(native_id).isdigit():
        return {"coaches": [], "transfers": [], "injury_reports": []}

    coaches = []
    for row in (ProviderProductEntity.objects.filter(
        provider_slug="api_football", entity_type="coach",
        source_endpoint="/coachs", data__team__id=int(native_id),
    ).order_by("-observed_at", "-source_observation_id")[:15]):
        d = row.data
        if not isinstance(d, dict) or not _native(d.get("team"), native_id):
            continue
        name = _text(d.get("name"))
        if name and name not in {c["name"] for c in coaches}:
            coaches.append({
                "name": name,
                "age": _numbers(d.get("age")),
                "nationality": _text(d.get("nationality")),
                "source": SOURCE,
            })
    transfers, injuries = [], []
    if squad_source == "api_football":
        # Two indexed bulk reads, not 2N SQL queries on every club page.
        players = {
            str(p["id"]): _text(p.get("name"))
            for p in squad if isinstance(p, dict)
            and str(p.get("id") or "").isdigit() and int(p["id"]) > 0
        }
        ids = sorted(players)[:100]
        seen_transfers, seen_injuries = set(), set()
        for row in (ProviderProductEntity.objects.filter(
            provider_slug="api_football", entity_type="transfer_history",
            source_endpoint="/transfers", external_id__in=ids,
        ).order_by("-observed_at", "-source_observation_id")[:1500]):
            if not _source_player(row, row.external_id):
                continue
            for event in row.data.get("transfers") or []:
                if not isinstance(event, dict):
                    continue
                teams = event.get("teams")
                if not isinstance(teams, dict):
                    continue
                origin, dest = teams.get("out"), teams.get("in")
                if not isinstance(origin, dict) or not isinstance(dest, dict):
                    continue
                if not (_native(origin, native_id) or _native(dest, native_id)):
                    continue
                date = _text(event.get("date"), 20)
                origin_name, dest_name = _text(origin.get("name")), _text(dest.get("name"))
                key = (row.external_id, date, str(origin.get("id")), str(dest.get("id")))
                if not date or not origin_name or not dest_name or key in seen_transfers:
                    continue
                seen_transfers.add(key)
                transfers.append({
                    "player_id": int(row.external_id),
                    "player_name": players[row.external_id],
                    "date": date, "from_team": origin_name,
                    "to_team": dest_name,
                    "type": _text(event.get("type"), 80),
                    "source": SOURCE,
                })

        for row in (ProviderProductEntity.objects.filter(
            provider_slug="api_football", entity_type="injury",
            source_endpoint="/injuries", external_id__in=ids,
        ).order_by("-observed_at", "-source_observation_id")[:1500]):
            if not _source_player(row, row.external_id):
                continue
            team_data = row.data.get("team")
            if not _native(team_data, native_id):
                continue
            fixture = row.data.get("fixture")
            fixture = fixture if isinstance(fixture, dict) else {}
            event_date = _text(fixture.get("date"), 35)
            reason = _text(row.data.get("reason"))
            key = (row.external_id, str(fixture.get("id")), event_date, reason)
            if key in seen_injuries:
                continue
            seen_injuries.add(key)
            injuries.append({
                "player_id": int(row.external_id),
                "player_name": players[row.external_id],
                "date": event_date or row.observed_at.date().isoformat(),
                "reason": reason, "type": _text(row.data.get("type")),
                "team": _text(team_data.get("name")),
                "source": SOURCE,
            })
    transfers.sort(key=lambda x: x["date"], reverse=True)
    injuries.sort(key=lambda x: x["date"], reverse=True)
    return {
        "coaches": coaches[:5],
        "transfers": transfers[:18],
        "injury_reports": injuries[:12],
    }
