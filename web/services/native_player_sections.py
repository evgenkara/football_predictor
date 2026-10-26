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

# Exact API-Football native IDs independently identified in the supplied
# /players/teams sample. They are fallbacks when /teams metadata has not yet
# arrived; never infer a national side from order, nationality or name.
REVIEWED_NATIONAL_TEAM_IDS = frozenset({6, 10171, 16200, 12502})

# All are EXACT IDs originating from the same API-Football namespace.
# Match-derived cards are deliberately biography-only; season totals still
# require full /players observations.
PLAYER_CARD_ENDPOINTS = (
    "/players/profiles", "/players", "/players/squads",
    "/players/topscorers", "/players/topassists",
    "/players/topyellowcards", "/players/topredcards",
    "/fixtures/players", "/fixtures/lineups",
    "product_sync/api_football_current_squad",
    "product_sync/api_football_match_detail",
)


def _text(value, limit=160):
    return value.strip()[:limit] if isinstance(value, str) else ""


def _native(obj, native_id):
    return isinstance(obj, dict) and str(obj.get("id") or "") == str(native_id)


def _numbers(value):
    return value if type(value) is int and 0 <= value <= 10000 else None


def _source_player(row, native_id):
    """Strictly provider-native identity, including archived squad-only rows."""
    if not isinstance(row.data, dict):
        return None
    # Archive /players/squads indexes each player as the direct JSON object,
    # unlike /players and /players/profiles which wrap it in {"player": ...}.
    p = (
        row.data if row.source_endpoint in (
            "/players/squads",
            "product_sync/api_football_current_squad",
            "product_sync/api_football_match_detail",
        ) and row.entity_type == "player"
        else row.data.get("player")
    )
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
        source_endpoint__in=PLAYER_CARD_ENDPOINTS,
        external_id__in=native_ids,
    ).only("external_id", "data", "source_endpoint", "entity_type").iterator(chunk_size=100)):
        player = _source_player(row, row.external_id)
        if player and _text(player.get("name")):
            found.add(row.external_id)
    return found



def _dict(value):
    return value if isinstance(value, dict) else {}


def _metric(group, field):
    return _numbers(_dict(group).get(field))


def _rating(value):
    from math import isfinite
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not isfinite(number) or not 0 < number <= 10:
        return None
    return round(number, 2)


def _birth_date(value):
    from datetime import date
    try:
        day = date.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return day if date(1900, 1, 1) <= day <= date.today() else None


def _date_label(value):
    """Human-readable date from a real provider ISO day, never observation time."""
    from datetime import date
    if not isinstance(value, str):
        return "—"
    value = value.strip()
    if len(value) < 10 or not (
        value[4:5] == "-" and value[7:8] == "-"
        and value[:4].isdigit() and value[5:7].isdigit()
        and value[8:10].isdigit()
    ):
        return "—"
    try:
        parsed = date.fromisoformat(value[:10])
    except ValueError:
        return "—"
    if not 1900 <= parsed.year <= 2100:
        return "—"
    return parsed.strftime("%d.%m.%Y")


def _team_national_flags(ids):
    """Tri-state club/national classification by exact provider-native team ID.

    /players/teams has no authoritative national flag. Prefer the newest
    explicitly typed /teams observation with a matching native ID; a reviewed
    four-ID fallback covers the user-supplied example. Unknown stays None,
    never gets silently promoted into either career tab.
    """
    wanted = {str(value) for value in ids if str(value).isdigit() and int(value) > 0}
    result = {
        native_id: True for native_id in wanted
        if int(native_id) in REVIEWED_NATIONAL_TEAM_IDS
    }
    confirmed = set()
    if wanted:
        for meta in (ProviderProductEntity.objects.filter(
            provider_slug="api_football", entity_type="team",
            source_endpoint="/teams", external_id__in=wanted,
        ).order_by("-observed_at", "-source_observation_id")[:500]):
            native_id = str(meta.external_id)
            if native_id in confirmed:
                continue
            data = _dict(_dict(meta.data).get("team"))
            if str(data.get("id") or "") != native_id:
                continue
            if type(data.get("national")) is bool:
                result[native_id] = data["national"]
                confirmed.add(native_id)
    return result


def _player_team_memberships(native_id):
    """Full /players/teams years: memberships only, never invented statistics."""
    from web.services.media import team_logo_url

    seen = set()
    memberships = []
    for row in _player_rows(native_id, "player_team_history", ("/players/teams",))[:1]:
        data = _dict(row.data)
        if str(data.get("player_id") or "") != str(native_id):
            continue
        teams = data.get("teams")
        if not isinstance(teams, list):
            continue
        for entry in teams[:100]:
            team = _dict(_dict(entry).get("team"))
            native_team = team.get("id")
            if type(native_team) is not int or native_team <= 0:
                continue
            name = _text(team.get("name"))
            if not name:
                continue
            seasons = _dict(entry).get("seasons")
            if not isinstance(seasons, list):
                continue
            source_flag = team.get("national")
            for year in seasons[:120]:
                if type(year) is not int or not 1900 <= year <= 2100:
                    continue
                key = (year, native_team)
                if key in seen:
                    continue
                seen.add(key)
                memberships.append({
                    "season": year, "team": name, "team_id": native_team,
                    "team_logo": team_logo_url(str(native_team)),
                    "is_national": source_flag if type(source_flag) is bool else None,
                })
    return memberships[:200]


def player_trophies(native_id, limit=36):
    """Trophies are independently documented facts, not derived from stats."""
    result, seen = [], set()
    for row in _player_rows(native_id, "player_trophies", ("/trophies",))[:1]:
        data = _dict(row.data)
        if str(data.get("player_id") or "") != str(native_id):
            continue
        for item in data.get("trophies") or []:
            item = _dict(item)
            league, season = _text(item.get("league")), _text(item.get("season"), 20)
            place = _text(item.get("place"), 70)
            country = _text(item.get("country"))
            if not league or not season or not place:
                continue
            key = (season, league, country, place)
            if key in seen:
                continue
            seen.add(key)
            result.append({
                "league": league, "season": season,
                "country": country, "place": place, "source": SOURCE,
            })
    result.sort(key=lambda v: (v["season"], v["league"]), reverse=True)
    return result[:limit]


def player_sidelined(native_id, limit=30):
    """Past absences from /sidelined; Unknown end is NOT current status."""
    seen, result = set(), []
    for row in _player_rows(native_id, "sidelined", ("/sidelined",))[:140]:
        if not _source_player(row, native_id):
            continue
        item = _dict(row.data)
        start = _text(item.get("start"), 35)
        end = _text(item.get("end"), 35)
        reason = _text(item.get("type"), 160)
        if not start or not reason:
            continue
        key = (start, end, reason)
        if key in seen:
            continue
        seen.add(key)
        result.append({
            "date": start, "end": end, "reason": reason,
            "date_display": _date_label(start),
            "end_display": _date_label(end) if end else "",
            "source": SOURCE,
        })
    result.sort(key=lambda v: v["date"], reverse=True)
    return result[:limit]


def _career_clubs(statistics, transfers, memberships=()):
    """Only clubs explicitly named in a season or verified transfer event."""
    clubs = {}
    for stat in statistics:
        if stat.get("is_national") is not False:
            continue
        name = stat["team"]
        if not name:
            continue
        key = name.casefold()
        if key not in clubs:
            clubs[key] = {"name": name, "season": stat["season"], "evidence": "season"}
    for transfer in transfers:
        for name in (transfer["to_team"], transfer["from_team"]):
            key = name.casefold()
            if name and key not in clubs:
                clubs[key] = {"name": name, "season": None, "evidence": "transfer"}
    for member in memberships:
        if member.get("is_national") is not False:
            continue
        name = member["team"]
        key = name.casefold()
        if key not in clubs:
            clubs[key] = {
                "name": name, "season": member["season"],
                "evidence": "players/teams",
            }
    return list(clubs.values())[:36]


def _career_season_summary(statistics, memberships=()):
    """One club/year row, combining distinct competition statistics.

    Missing measurements stay unknown (None), not zero. Incoming statistics
    are already de-duplicated by provider league, season and native team ID.
    A player can have multiple clubs in one year: do not merge them.
    """
    from web.services.media import team_logo_url

    by_team_season = {}
    fields = ("appearances", "minutes", "lineups", "goals", "assists",
              "yellow_cards", "red_cards", "yellowred_cards",
              "saves", "conceded")
    for item in statistics:
        season, name = item.get("season"), _text(item.get("team"))
        if type(season) is not int or not name:
            continue
        team_id = item.get("team_id")
        native_id = str(team_id) if type(team_id) is int and team_id > 0 else ""
        # Use native ID whenever possible; avoid guessing clubs by fuzzy name.
        team_key = native_id if native_id else "name:" + name.casefold()
        key = (season, team_key)
        if key not in by_team_season:
            by_team_season[key] = {
                "season": season,
                "team": name,
                "team_id": native_id,
                "team_logo": team_logo_url(native_id) if native_id else None,
                "competitions": [],
                "details": [],
                "is_national": item.get("is_national"),
                "is_history_only": False,
                **{field: None for field in fields},
            }
        row = by_team_season[key]
        league = _text(item.get("league"))
        if league and league not in row["competitions"]:
            row["competitions"].append(league)
        row["details"].append(item)
        for field in fields:
            value = item.get(field)
            if type(value) is int and value >= 0:
                row[field] = (row[field] or 0) + value

    # /players/teams gives membership by season, never appearances, goals,
    # cards or minutes. Missing stats remain None and print as '—'.
    for member in memberships:
        season, team_id = member["season"], member["team_id"]
        key = (season, str(team_id))
        # Native team IDs, not matching spellings, prove a membership.
        # Two clubs or national sides can share the same display name.
        if key in by_team_season:
            # Both endpoints refer to the same team/season ID. Prefer
            # confirmed team type over a missing flag, without double-counting.
            if by_team_season[key]["is_national"] is None:
                by_team_season[key]["is_national"] = member["is_national"]
            continue
        by_team_season[key] = {
            "season": season, "team": member["team"],
            "team_id": str(team_id), "team_logo": member["team_logo"],
            "competitions": [], "details": [],
            "is_national": member["is_national"], "is_history_only": True,
            **{field: None for field in fields},
        }
    return sorted(
        by_team_season.values(),
        key=lambda x: (x["season"], x["team"].casefold()), reverse=True,
    )


def _national_side_name(names):
    """Presentation-only classification; never used to verify an identity.

    Wikidata career P54 contains both clubs and national selections. These
    exact phrases avoid mistaking club names such as 'Club Nacional' for a
    national side. Unclear teams remain in the clubs view, labeled Wikidata.
    """
    values = " | ".join(str(name or "").casefold() for name in names)
    return any(cue in values for cue in (
        "national football team", "national under-", "national under ",
        "national soccer team", "сборная ", "збірна ",
        "національна збірна", "сборную ", "збірної ",
        "équipe nationale", "selección nacional",
    ))


def _unified_career_table(season_rows, wikimedia):
    """One switchable view, with separate source-provenanced measurements.

    API-Football values are season totals; Wikidata P54 values are usually
    whole-career *period* totals. Never split or combine the latter into
    invented seasons. Keep per-competition detail on the appropriate season.
    """
    result = {"clubs": [], "national": [], "unclassified": []}
    for row in season_rows:
        item = {
            **row,
            "period": str(row["season"]),
            "source": "API-Football",
            "is_period": False,
            "sort_year": row["season"],
        }
        bucket = (
            "national" if row.get("is_national") is True else
            "clubs" if row.get("is_national") is False else "unclassified"
        )
        result[bucket].append(item)

    for row in (wikimedia or {}).get("career") or []:
        if not isinstance(row, dict) or not str(row.get("name") or "").strip():
            continue
        period_start, period_end = row.get("from"), row.get("to")
        period = (
            f'{period_start}–{period_end}' if period_start and period_end
            else f'{period_start}–…' if period_start
            else f'…–{period_end}' if period_end else "—"
        )
        names = (row.get("names") or {}).values()
        national = _national_side_name([row["name"], *names])
        item = {
            "period": period, "team": row["name"],
            "team_logo": None, "team_id": "",
            "appearances": row.get("matches"), "goals": row.get("goals"),
            "assists": None, "yellow_cards": None, "red_cards": None,
            "minutes": None, "saves": None, "conceded": None,
            "details": [], "competitions": [],
            "source": "Wikidata", "is_period": True,
            "is_national": national, "sort_year": period_end or period_start or 0,
        }
        result["national" if national else "clubs"].append(item)

    for items in result.values():
        items.sort(
            key=lambda row: (
                row["sort_year"],
                not row["is_period"],
                str(row["team"]).casefold(),
            ),
            reverse=True,
        )
    return result


def player_profile(native_id):
    """Expanded, strictly source-native profile; no server-side provider HTTP."""
    if type(native_id) is not int or native_id <= 0:
        return None
    from django.utils import timezone
    from web.services.media import player_photo_url
    from web.services.player_nationality import nationality_flag

    native = str(native_id)
    # Match-detail cards can dominate the newest 600 rows of an active
    # player and hide previously delivered older /players seasons and their
    # authoritative /players/profiles biography. Read these two source-native
    # lanes independently, without changing delivery cursors or fetching
    # football-provider data while rendering a page.
    rows = list(_player_rows(
        native, "player", PLAYER_CARD_ENDPOINTS,
    )[:600])
    seen_product_rows = {row.pk for row in rows}
    for endpoints, limit in ((("/players",), 500),
                             (("/players/profiles",), 8)):
        for row in _player_rows(native, "player", endpoints)[:limit]:
            if row.pk not in seen_product_rows:
                rows.append(row)
                seen_product_rows.add(row.pk)
    verified = [
        (row, _source_player(row, native))
        for row in rows
        if _source_player(row, native) and _text(_source_player(row, native).get("name"))
    ]
    if not verified:
        return None

    # Detailed profile wins over statistics and a published squad-only card.
    # Stable sort preserves latest observation within one endpoint.
    priority = {
        "/players/profiles": 0, "/players": 1, "/players/squads": 2,
        "/players/topscorers": 3, "/players/topassists": 3,
        "/players/topyellowcards": 3, "/players/topredcards": 3,
        "/fixtures/players": 4, "/fixtures/lineups": 5,
        "product_sync/api_football_current_squad": 6,
        "product_sync/api_football_match_detail": 7,
    }
    verified.sort(key=lambda item: priority.get(item[0].source_endpoint, 99))
    primary_row, primary = verified[0]
    players = [player for _, player in verified]

    def pick(field, limit=160):
        return next((_text(player.get(field), limit)
                     for player in players if _text(player.get(field), limit)), "")

    def birth(field):
        return next((_text(_dict(player.get("birth")).get(field), 100)
                     for player in players
                     if _text(_dict(player.get("birth")).get(field), 100)), "")

    birthday = _birth_date(birth("date"))
    today = timezone.localdate()
    age = (today.year - birthday.year -
           ((today.month, today.day) < (birthday.month, birthday.day))) if birthday else None
    if age is None:
        age = next((_numbers(p.get("age")) for p in players
                    if _numbers(p.get("age")) is not None), None)
    raw_photo = pick("photo", 500)
    profile = {
        "id": native_id, "name": pick("name"),
        "firstname": pick("firstname"), "lastname": pick("lastname"),
        "nationality": pick("nationality"),
        "nationality_flag": nationality_flag(pick("nationality")),
        "age": age,
        "birth_date": birthday.isoformat() if birthday else "",
        "birth_place": birth("place"), "birth_country": birth("country"),
        "height": pick("height", 32), "weight": pick("weight", 32),
        # Same verified API-Football player ID is used for the portrait in
        # squads, starting XIs and the player page, even for a squad-only card.
        # The image element retains its visual fallback if media is unavailable.
        "photo": player_photo_url(native_id, raw_photo),
        "position": "", "number": None,
    }

    stats, seen = [], set()
    for row in rows:
        if row.source_endpoint != "/players" or not _source_player(row, native):
            continue
        for item in row.data.get("statistics") or []:
            if not isinstance(item, dict):
                continue
            team, league = _dict(item.get("team")), _dict(item.get("league"))
            games = _dict(item.get("games"))
            if not _text(team.get("name")) or not _text(league.get("name")):
                continue
            season = league.get("season")
            season = season if type(season) is int and 1900 <= season <= 2100 else None
            key = (str(league.get("id")), str(season), str(team.get("id")))
            if key in seen:
                continue
            seen.add(key)
            goals, cards = _dict(item.get("goals")), _dict(item.get("cards"))
            shots, passes = _dict(item.get("shots")), _dict(item.get("passes"))
            tackles, duels = _dict(item.get("tackles")), _dict(item.get("duels"))
            dribbles, fouls = _dict(item.get("dribbles")), _dict(item.get("fouls"))
            penalty, subs = _dict(item.get("penalty")), _dict(item.get("substitutes"))
            stats.append({
                "team": _text(team.get("name")),
                "is_national": (
                    team.get("national")
                    if type(team.get("national")) is bool else None
                ),
                "team_id": team.get("id") if type(team.get("id")) is int and team["id"] > 0 else None,
                "league": _text(league.get("name")),
                "season": season, "position": _text(games.get("position"), 40),
                "number": _metric(games, "number"), "rating": _rating(games.get("rating")),
                "appearances": _metric(games, "appearences"),
                "lineups": _metric(games, "lineups"), "minutes": _metric(games, "minutes"),
                "goals": _metric(goals, "total"), "assists": _metric(goals, "assists"),
                "conceded": _metric(goals, "conceded"), "saves": _metric(goals, "saves"),
                "yellow_cards": _metric(cards, "yellow"), "red_cards": _metric(cards, "red"),
                "yellowred_cards": _metric(cards, "yellowred"),
                "shots_total": _metric(shots, "total"), "shots_on": _metric(shots, "on"),
                "passes_total": _metric(passes, "total"), "passes_key": _metric(passes, "key"),
                "passes_accuracy": (_text(passes.get("accuracy"), 16)
                                    if isinstance(passes.get("accuracy"), str)
                                    else _metric(passes, "accuracy")),
                "tackles_total": _metric(tackles, "total"),
                "blocks": _metric(tackles, "blocks"),
                "interceptions": _metric(tackles, "interceptions"),
                "duels_total": _metric(duels, "total"), "duels_won": _metric(duels, "won"),
                "dribbles_attempts": _metric(dribbles, "attempts"),
                "dribbles_success": _metric(dribbles, "success"),
                "fouls_drawn": _metric(fouls, "drawn"),
                "fouls_committed": _metric(fouls, "committed"),
                "penalty_scored": _metric(penalty, "scored"),
                "penalty_missed": _metric(penalty, "missed"),
                "penalty_saved": _metric(penalty, "saved"),
                "sub_in": _metric(subs, "in"),
                "sub_out": _metric(subs, "out"),
                "sub_bench": _metric(subs, "bench"),
            })
            if len(stats) >= 500:
                break
        if len(stats) >= 500:
            break
    # Correct chronological display even when snapshots arrive out of order.
    stats.sort(key=lambda s: (s["season"] or 0, s["appearances"] or 0), reverse=True)
    latest = stats[0] if stats else None
    if latest:
        profile["position"] = latest["position"]
        profile["number"] = latest["number"]
    if not profile["position"]:
        profile["position"] = pick("position", 40) or pick("pos", 8)
    if profile["number"] is None:
        profile["number"] = next(
            (_numbers(p.get("number")) for p in players
             if _numbers(p.get("number")) is not None), None,
        )
    if not profile["position"] or profile["number"] is None:
        # API-Football /fixtures/players has exact per-match player position
        # and shirt number under games. NEVER sum those into season stats.
        for row in rows:
            if row.source_endpoint != "/fixtures/players":
                continue
            values = row.data.get("statistics") or []
            games = _dict(values[0].get("games")) if (
                isinstance(values, list) and values
                and isinstance(values[0], dict)
            ) else {}
            if not profile["position"]:
                profile["position"] = _text(games.get("position"), 40)
            if profile["number"] is None:
                profile["number"] = _numbers(games.get("number"))
            if profile["position"] and profile["number"] is not None:
                break

    transfers = player_transfers(native_id, limit=30)
    memberships = _player_team_memberships(native_id)
    # A single native-ID map classifies BOTH archived /players statistics
    # and /players/teams memberships, irrespective of observation order.
    team_types = _team_national_flags(
        [item["team_id"] for item in stats if item.get("team_id")]
        + [item["team_id"] for item in memberships]
    )
    for item in (*stats, *memberships):
        native_team_id = item.get("team_id")
        if native_team_id and str(native_team_id) in team_types:
            item["is_national"] = team_types[str(native_team_id)]
    seasonal_career = _career_season_summary(stats, memberships)
    # A season snapshot must use the SAME native team + year as the latest
    # actual competition, but sum all known competitions for that club/year.
    # Never aggregate two clubs in one season or guess national-team status.
    latest_season_totals = next((
        row for row in seasonal_career
        if latest is not None
        and row["season"] == latest["season"]
        and (
            (row.get("team_id") and str(row["team_id"]) == str(latest.get("team_id")))
            or (not row.get("team_id") and not latest.get("team_id")
                and row["team"] == latest["team"])
        )
        and not row["is_history_only"]
    ), None)
    # The header reports the latest available season/competition, regardless
    # of whether /teams has delivered the team type yet. The career tabs
    # remain strictly typed; missing club/national metadata must not hide
    # established rating, minutes, goals or other seasonal facts.
    # Read only verified offline cache. No Wikipedia requests in a page view.
    from django.utils.translation import get_language
    from web.services.wikimedia_enrichment import cached_enrichment
    lang = str(get_language() or "ru").split("-")[0]
    wm = cached_enrichment(native_id, language=lang)
    if wm:
        # Supplement missing source fields only; API-Football is authoritative
        # wherever it already reports a valid player measurement or birthplace.
        facts = wm.get("facts") or {}
        if not profile["birth_place"] and facts.get("birth_place"):
            profile["birth_place"] = facts["birth_place"]
        if not profile["height"] and facts.get("height_cm") is not None:
            profile["height"] = f'{facts["height_cm"]} cm'
        if not profile["weight"] and facts.get("weight_kg") is not None:
            profile["weight"] = f'{facts["weight_kg"]} kg'
        if not profile["nationality"] and facts.get("citizenship"):
            profile["nationality"] = facts["citizenship"]
            profile["nationality_flag"] = nationality_flag(facts["citizenship"])
    labels = {
        "ru": ("Биография", "Карьера: клубы и сборные (Wikidata)", "Команда",
               "Годы", "Матчи", "Голы", "Wikipedia (сокращённый отрывок)",
               "Данные Wikidata", "Статистика по периодам может быть неполной."),
        "uk": ("Біографія", "Кар'єра: клуби та збірні (Wikidata)", "Команда",
               "Роки", "Матчі", "Голи", "Wikipedia (скорочений уривок)",
               "Дані Wikidata", "Статистика за періодами може бути неповною."),
        "en": ("Biography", "Teams and national sides (Wikidata)", "Team",
               "Years", "Matches", "Goals", "Wikipedia (shortened excerpt)",
               "Wikidata source", "Career-period statistics may be incomplete."),
    }.get(lang, ("Биография", "Клубная карьера по Wikidata", "Клуб",
                 "Годы", "Матчи", "Голы", "Источник: Wikipedia",
                 "Данные Wikidata", "Статистика по периодам может быть неполной."))
    career_ui = {
        "ru": {
            "clubs": "Клубная карьера", "national": "Сборные",
            "unverified": "Тип команды уточняется",
            "unverified_note": "Клуб или сборная определяется по данным API-Football /teams.",
            "period": "Сезон / период", "source": "Источник", "season_source": "Матчевые данные",
            "details": "По турнирам", "empty": "Подтверждённых данных пока нет",
            "note": "Wikidata: показатели за весь период, не за отдельный сезон.",
            "membership_source": "Сезоны выступлений", "stats_note": "— означает, что данные за сезон отсутствуют.",
        },
        "uk": {
            "clubs": "Клубна кар'єра", "national": "Збірні",
            "unverified": "Тип команди уточнюється",
            "unverified_note": "Клуб або збірна визначаються за даними API-Football /teams.",
            "period": "Сезон / період", "source": "Джерело", "season_source": "Дані матчів",
            "details": "За турнірами", "empty": "Підтверджених даних поки немає",
            "note": "Wikidata: показники за весь період, а не окремий сезон.",
            "membership_source": "Сезони виступів", "stats_note": "— означає, що статистика сезону відсутня.",
        },
        "en": {
            "clubs": "Club career", "national": "National teams",
            "unverified": "Team type pending verification",
            "unverified_note": "Club or national-team identity is resolved from API-Football /teams.",
            "period": "Season / period", "source": "Source", "season_source": "Match data",
            "details": "Competitions", "empty": "No verified data yet",
            "note": "Wikidata figures cover an entire period, not a single season.",
            "membership_source": "Seasons played", "stats_note": "— indicates unavailable season statistics.",
        },
    }.get(lang, {})
    extra_labels = {
        "ru": ("Достижения", "Достижения и трофеи", "Периоды отсутствия",
               "Даты из архива API-Football; неизвестная дата окончания не означает текущую травму.",
               "Удары", "В створ", "Ключевые передачи", "Точность передач",
               "Отборы", "Перехваты", "Выигранные единоборства",
               "Успешный дриблинг", "Фолы", "Пенальти", "Рейтинг",
               "Сейвы", "Пропущенные голы"),
        "uk": ("Досягнення", "Досягнення та трофеї", "Періоди відсутності",
               "Архівні дати API-Football; невідома дата завершення не означає поточну травму.",
               "Удари", "У площину", "Ключові передачі", "Точність передач",
               "Відбори", "Перехоплення", "Виграні єдиноборства",
               "Вдалий дриблінг", "Фоли", "Пенальті", "Рейтинг",
               "Сейви", "Пропущені голи"),
        "en": ("Honours", "Honours and trophies", "Periods unavailable",
               "Archived API-Football dates; unknown end dates do not confirm current injury.",
               "Shots", "On target", "Key passes", "Pass accuracy",
               "Tackles", "Interceptions", "Duels won",
               "Successful dribbles", "Fouls", "Penalties", "Rating",
               "Saves", "Goals conceded"),
    }
    career_ui.update(dict(zip(
        ("honours", "trophies", "sidelined", "sidelined_note",
         "shots", "shots_on", "key_passes", "pass_accuracy",
         "tackles", "interceptions", "duels", "dribbles",
         "fouls", "penalties", "rating", "saves", "conceded"),
        extra_labels.get(lang, extra_labels["ru"]),
    )))
    return {
        "career_ui": career_ui,
        "wikimedia": wm,
        "wikimedia_labels": dict(zip(
            ("biography", "career", "club", "years", "matches", "goals",
             "source", "wikidata", "disclaimer"), labels,
        )),
        "player": profile, "statistics": stats, "latest_season": latest,
        "latest_season_totals": latest_season_totals,
        "career_by_season": seasonal_career,
        "career_table": _unified_career_table(seasonal_career, wm),
        "has_membership_history": bool(memberships),
        "career_clubs": _career_clubs(stats, transfers, memberships),
        "transfers": transfers,
        "injury_reports": player_injury_reports(native_id),
        "sidelined_reports": player_sidelined(native_id),
        "trophies": player_trophies(native_id),
        "source": SOURCE, "observed_at": primary_row.observed_at,
    }


def player_transfers(native_id, *, team_native_id=None, limit=12):
    if type(native_id) is not int or native_id <= 0:
        return []
    from web.services.media import team_logo_url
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
            key = (when, str(origin.get("id")), str(dest.get("id")),
                   _text(event.get("type"), 80))
            if key in seen:
                continue
            seen.add(key)
            result.append({
                "date": when, "date_display": _date_label(when),
                "from_team": _text(origin.get("name")),
                "to_team": _text(dest.get("name")),
                "from_team_id": origin.get("id") if type(origin.get("id")) is int and origin["id"] > 0 else None,
                "to_team_id": dest.get("id") if type(dest.get("id")) is int and dest["id"] > 0 else None,
                "from_team_logo": team_logo_url(str(origin["id"])) if type(origin.get("id")) is int and origin["id"] > 0 else None,
                "to_team_logo": team_logo_url(str(dest["id"])) if type(dest.get("id")) is int and dest["id"] > 0 else None,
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
    for row in _player_rows(native_id, "injury", ("/injuries",))[:600]:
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
            # Observation time is when we downloaded the provider response,
            # never a medical incident date.
            "date": when, "date_display": _date_label(when),
            "reason": _text(row.data.get("reason")),
            "type": _text(row.data.get("type")),
            "team": _text(team.get("name")) if isinstance(team, dict) else "",
            "source": SOURCE,
        })
    # Valid incident dates first, most recent first. Missing/malformed
    # source dates must not outrank known injuries.
    result.sort(
        key=lambda item: (
            item["date_display"] != "—",
            item["date"][:10] if item["date_display"] != "—" else "",
        ),
        reverse=True,
    )
    return result[:limit]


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
    # The source player identity was validated above; a public link also
    # requires a real saved profile, never a guessed URL or cross-provider ID.
    related = transfers[:18] + injuries[:12]
    available = published_player_ids([row["player_id"] for row in related])
    for row in related:
        if str(row["player_id"]) in available:
            row["profile_url"] = player_url(row["player_id"])
    return {
        "coaches": coaches[:5],
        "transfers": transfers[:18],
        "injury_reports": injuries[:12],
    }
