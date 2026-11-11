from __future__ import annotations

import re
from datetime import timedelta

from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import get_language
from django.utils.dateparse import parse_datetime
from django.utils.translation import gettext_lazy as _

from football.models import (
    ExternalTeamId,
    Match,
    MatchStatistics,
    RawMatchData,
    TournamentStandings,
)
from web.services.media import player_photo_url, team_logo_url, trusted_pfl_team_logo, official_pfl_logo_source, PFL_OFFICIAL_CLUB_LOGO_EXCEPTIONS
from web.services.player_nationality import country_code, nationality_flag
from web.templatetags.entity_names import localize_entity_name, ukrainian_division


API_FOOTBALL = "api_football"

LIVE_API_STATUSES = {
    "1H",
    "HT",
    "2H",
    "ET",
    "BT",
    "P",
    "LIVE",
    "INT",
}

FINISHED_API_STATUSES = {
    "FT",
    "AET",
    "PEN",
}

STAT_METRICS = (
    ("Expected Goals", "xG"),
    ("Ball Possession", _("Владение")),
    ("Total Shots", _("Удары")),
    ("Shots on Goal", _("Удары в створ")),
    ("Shots off Goal", _("Удары мимо")),
    ("Blocked Shots", _("Заблокированные удары")),
    ("Corner Kicks", _("Угловые")),
    ("Offsides", _("Офсайды")),
    ("Fouls", _("Фолы")),
    ("Yellow Cards", _("Жёлтые карточки")),
    ("Red Cards", _("Красные карточки")),
    ("Goalkeeper Saves", _("Сейвы")),
    ("Total passes", _("Передачи")),
    ("Passes accurate", _("Точные передачи")),
    ("Passes %", _("Точность передач")),
)


# The archive delivery channel preserves complete per-fixture responses
# separately from the narrow 30-hour canonical RawMatchData sync window.
ARCHIVE_MATCH_DETAIL_KINDS = {
    "event": "match_event",
    "statistics": "match_statistics",
    "lineups": "match_lineups",
    "players": "match_players",
}


def _latest_raw(match, data_type):
    canonical = (
        RawMatchData.objects
        .filter(match=match, provider=API_FOOTBALL, data_type=data_type)
        .order_by("-fetched_at", "-id")
        .first()
    )
    # A canonical RAW snapshot may contain a successful but empty API
    # response. A verified nonempty archive can fill that gap even when
    # the empty response is newer. Preserve nonempty canonical LIVE content
    # and never reintroduce stale LIVE events.
    canonical_rows = _response(canonical)
    if canonical_rows:
        return canonical

    kind = ARCHIVE_MATCH_DETAIL_KINDS.get(data_type)
    if not kind:
        return canonical

    # A provider-native row may be attached to a match ONLY by the verified,
    # safe ProviderMatchLink accepted at archive export time. Never match
    # fixture names, dates or player IDs across provider namespaces.
    from types import SimpleNamespace
    from provider_data.product_models import ProviderProductEntity

    for row in (
        ProviderProductEntity.objects.filter(
            provider_slug=API_FOOTBALL, entity_type=kind,
            canonical_model="football.match", canonical_id=match.pk,
        )
        .order_by("-observed_at", "-source_observation_id")[:3]
    ):
        data = row.data
        if (isinstance(data, dict)
                and str(data.get("fixture_id") or "") == row.external_id
                and isinstance(data.get("response"), list)
                and data["response"]
                and ((match.status or "").lower() != "live"
                     or row.observed_at >= timezone.now() - timedelta(minutes=12))):
            return SimpleNamespace(data={"response": data["response"]},
                                   fetched_at=row.observed_at)
    return canonical

def _response(raw):
    if raw is None:
        return []

    data = raw.data

    if not isinstance(data, dict):
        return []

    response = data.get("response")

    if not isinstance(response, list):
        return []

    return response


def _verified_pfl_event_rows(match):
    """Finished-only verified PFL 0:0 and scored-goal postmatch events.

    No provider_data access on the public site; trust only the normalized,
    provenance-bearing event rows already delivered by Product Sync.
    """
    if ((match.status or "").lower() != "finished"
            or type(match.home_score) is not int
            or type(match.away_score) is not int
            or not 0 <= match.home_score <= 20
            or not 0 <= match.away_score <= 20):
        return []
    raw = RawMatchData.objects.filter(
        match=match, provider="pfl_official", data_type="event",
    ).first()
    if raw is None or not isinstance(raw.data, dict):
        return []
    source = raw.data.get("_source")
    if not isinstance(source, dict) or (
        source.get("provider") != "pfl_official"
        or source.get("normalizer") != "verified_multisource_match_center_v1"
        or source.get("source_normalizer") not in (
            "pfl_postmatch_timeline_v1", "pfl_postmatch_timeline_v2",
            "pfl_postmatch_timeline_v3", "pfl_postmatch_timeline_v4", "pfl_postmatch_timeline_v5", "pfl_postmatch_timeline_v6", "pfl_postmatch_timeline_v7",
        )
        or type(source.get("snapshot_id")) is not int
        or type(source.get("print_snapshot_id")) is not int
        or not str(source.get("external_match_id") or "").isdigit()
    ):
        return []
    if (source.get("source_normalizer") == "pfl_postmatch_timeline_v1"
            and (match.home_score, match.away_score) != (0, 0)):
        return []
    stamp = parse_datetime(str(source.get("snapshot_fetched_at") or ""))
    if stamp is None or timezone.is_naive(stamp) or stamp > timezone.now():
        return []
    rows = _response(raw)
    if not 1 <= len(rows) <= 80:
        return []
    goals = {"home": 0, "away": 0}
    for row in rows:
        if not isinstance(row, dict):
            return []
        event_type = row.get("type")
        detail = row.get("detail")
        if (event_type, detail) not in (
            ("subst", "Substitution"), ("Card", "Yellow Card"),
            ("Card", "Red Card"), ("Goal", "Normal Goal"),
            ("Goal", "Penalty"), ("Goal", "Own Goal"),
            ("Goal", "Missed Penalty"),
        ):
            return []
        if (detail == "Missed Penalty" and source.get("source_normalizer") not in (
            "pfl_postmatch_timeline_v6", "pfl_postmatch_timeline_v7",
        )):
            return []
        if (detail == "Own Goal" and source.get("source_normalizer") not in (
            "pfl_postmatch_timeline_v4", "pfl_postmatch_timeline_v5", "pfl_postmatch_timeline_v6", "pfl_postmatch_timeline_v7",
        )):
            return []
        team = row.get("team")
        player = row.get("player")
        timing = row.get("time")
        if (not isinstance(team, dict) or not isinstance(player, dict)
                or not isinstance(timing, dict)
                or team.get("id") is not None
                or player.get("id") is not None
                or (team.get("name") not in (
                    match.home_team.name, match.away_team.name
                ))
                or not isinstance(player.get("name"), str)
                or not player["name"].strip()
                or type(timing.get("elapsed")) is not int
                or not 1 <= timing["elapsed"] <= 120
                or (timing.get("extra") is not None
                    and (type(timing["extra"]) is not int
                         or not 1 <= timing["extra"] <= 20))):
            return []
        assist = row.get("assist")
        if (not isinstance(assist, dict) or assist.get("id") is not None
                or (event_type == "subst"
                    and not isinstance(assist.get("name"), str))):
            return []
        if event_type == "Goal" and detail != "Missed Penalty":
            side = ("home" if team["name"] == match.home_team.name else "away")
            beneficiary = ("away" if side == "home" else "home") if detail == "Own Goal" else side
            goals[beneficiary] += 1
    if (goals["home"], goals["away"]) != (match.home_score, match.away_score):
        return []
    return rows


def _select_match_event_rows(match, primary, team_ids):
    """Prefer independently score-verified PFL over a partial API timeline.

    Finished scored PFL v2 is fully checked against the official print score,
    roster identities and known glyphs before reaching this function.
    For scored fixtures, every API-Football event must have a distinct
    same-team/type official counterpart within one minute. The API can omit
    events but cannot introduce contradictory ones. For 0:0 v1 retain the
    stricter exact-count precedent. Never mutate source-native RAW.
    """
    primary = primary if isinstance(primary, list) else []
    official = _verified_pfl_event_rows(match)
    if not official:
        return primary, ("api_football" if primary else None)
    if not primary:
        return official, "pfl_official"

    def signatures(rows, *, official_source=False):
        moments = {}
        for event in rows:
            if not isinstance(event, dict):
                return None
            kind = _event_kind(event)
            side = _event_side(event, match, team_ids)
            time = event.get("time")
            if kind not in ("substitution", "yellow-card", "red-card", "goal", "own-goal", "missed-penalty") or side not in ("home", "away"):
                return None
            if kind == "goal":
                detail = str(event.get("detail") or "").strip().casefold()
                if detail == "own goal":
                    kind = "own-goal"
                    # Official PFL team is the defender's club. The
                    # API-Football goal event team identifies the
                    # credited beneficiary. Compare credit-side, not
                    # footballer-side, to avoid reversing an own goal.
                    if official_source:
                        side = "away" if side == "home" else "home"
            if not isinstance(time, dict) or type(time.get("elapsed")) is not int:
                return None
            extra = time.get("extra")
            if extra is not None and type(extra) is not int:
                return None
            elapsed = time["elapsed"]
            if not 1 <= elapsed <= 120 or not 0 <= (extra or 0) <= 20:
                return None
            moments.setdefault((side, kind), []).append(elapsed + (extra or 0))
        return {key: sorted(times) for key, times in moments.items()}

    a = signatures(primary)
    b = signatures(official, official_source=True)
    if a is None or b is None:
        return primary, "api_football"

    # The 0:0 v1 policy remains unchanged. Scored PFL v2 has extra
    # independent full-time score corroboration: accept a *subset* of
    # provider observations when every observed event is accounted for.
    scored = (match.home_score, match.away_score) != (0, 0)
    if scored and len(primary) > len(official):
        return primary, "api_football"
    if not scored and a.keys() != b.keys():
        return primary, "api_football"

    corroborated_own_goal = any(
        key[1] == "own-goal" and a.get(key) and b.get(key)
        for key in b
    )
    for key, provider_minutes in a.items():
        authoritative = b.get(key, [])
        if (len(provider_minutes) > len(authoritative)
                or (not scored and len(provider_minutes) != len(authoritative))):
            return primary, "api_football"

        # Saved match 16734: PFL own goal 69' vs API 68', ordinary
        # equalizer 79' vs API 77'. Allow +/-2 for a SINGLE ordinary
        # goal only when this fixture also contains a cross-source
        # corroborated own goal. All substitutions, cards, own goals,
        # other goals and previous PFL v1-v3 timelines stay at +/-1.
        tolerance = (
            2 if (scored and corroborated_own_goal
                  and key[1] == "goal"
                  and len(provider_minutes) == len(authoritative) == 1)
            else 1
        )

        # Sorted subset pairing must not shift after omitted incidents.
        i = j = 0
        while i < len(provider_minutes) and j < len(authoritative):
            observed = provider_minutes[i]
            minute = authoritative[j]
            if abs(observed - minute) <= tolerance:
                i += 1
                j += 1
            elif minute < observed - tolerance:
                j += 1
            else:
                return primary, "api_football"
        if i != len(provider_minutes):
            return primary, "api_football"

    return official, "pfl_official"

def _team_external_ids(match):
    rows = (
        ExternalTeamId.objects
        .filter(
            provider=API_FOOTBALL,
            team_id__in=[
                match.home_team_id,
                match.away_team_id,
            ],
        )
        .values_list(
            "team_id",
            "external_id",
        )
    )

    return {
        team_id: str(external_id)
        for team_id, external_id in rows
    }


def _event_side(
    event,
    match,
    team_ids,
):
    team = event.get("team") or {}

    external_id = team.get("id")

    if external_id is not None:
        external_id = str(external_id)

        if external_id == team_ids.get(
            match.home_team_id
        ):
            return "home"

        if external_id == team_ids.get(
            match.away_team_id
        ):
            return "away"

    name = (
        team.get("name")
        or ""
    ).strip().casefold()

    if name == match.home_team.name.strip().casefold():
        return "home"

    if name == match.away_team.name.strip().casefold():
        return "away"

    return "neutral"


def _event_icon(event):
    event_type = (
        event.get("type")
        or ""
    ).casefold()

    detail = (
        event.get("detail")
        or ""
    ).casefold()

    if event_type == "goal":
        if "missed penalty" in detail:
            return "✕"

        return "⚽"

    if event_type == "card":
        if "red" in detail:
            return "🟥"

        return "🟨"

    if event_type in {
        "subst",
        "substitution",
    }:
        return "↔"

    if event_type == "var":
        return "VAR"

    return "•"


def _event_kind(event):
    event_type = str(event.get("type") or "").strip().casefold()
    detail = str(event.get("detail") or "").strip().casefold()

    if event_type == "goal":
        return "missed-penalty" if detail == "missed penalty" else "goal"
    if event_type == "card":
        return "red-card" if "red" in detail else "yellow-card"
    if event_type in {"subst", "substitution"}:
        return "substitution"
    if event_type == "var":
        return "var"
    return "other"


def _event_minute(event):
    time = event.get("time") or {}

    elapsed = time.get("elapsed")
    extra = time.get("extra")

    if elapsed is None:
        return "—"

    if extra:
        return f"{elapsed}+{extra}′"

    return f"{elapsed}′"


def _event_sort_key(event):
    time = event.get("time") or {}

    return (
        time.get("elapsed") or 0,
        time.get("extra") or 0,
    )


def _build_events(
    rows,
    match,
    team_ids,
):
    result = []

    for row in rows:
        if not isinstance(row, dict):
            continue

        player = row.get("player") or {}
        assist = row.get("assist") or {}
        team = row.get("team") or {}

        result.append(
            {
                "minute": _event_minute(row),
                "side": _event_side(
                    row,
                    match,
                    team_ids,
                ),
                "icon": _event_icon(row),
                "kind": _event_kind(row),
                "type": row.get("type") or "",
                "detail": row.get("detail") or "",
                "comments": row.get("comments") or "",
                "player": player.get("name") or "",
                "assist": assist.get("name") or "",
                "team": team.get("name") or "",
                "_sort": _event_sort_key(row),
            }
        )

    # Chronological order: kickoff to full time.
    result.sort(key=lambda item: item["_sort"])

    def period_of(event):
        elapsed = event["_sort"][0]
        if elapsed <= 45:
            return 1
        if elapsed <= 90:
            return 2
        return 3

    period_goals = {
        1: {"home": 0, "away": 0},
        2: {"home": 0, "away": 0},
        3: {"home": 0, "away": 0},
    }

    running = {"home": 0, "away": 0}

    for event in result:
        period = period_of(event)
        event["_period"] = period

        if event["kind"] != "goal":
            continue

        side = event["side"]
        if side not in ("home", "away"):
            continue

        detail = str(event.get("detail") or "").casefold()
        if "own goal" in detail:
            side = "away" if side == "home" else "home"

        running[side] += 1
        period_goals[period][side] += 1

        event["_running_score"] = (
            f"{running['home']}:{running['away']}"
        )

    # Only display reconstructed goal scores when they
    # reconcile with the official scoreboard.
    scores_verified = (
        match.home_score is not None
        and match.away_score is not None
        and running["home"] == match.home_score
        and running["away"] == match.away_score
    )

    period_labels = {
        1: _("1-й тайм"),
        2: _("2-й тайм"),
        3: _("Дополнительное время"),
    }

    last_period = None

    for event in result:
        period = event["_period"]

        if period != last_period:
            event["period_header"] = period_labels[period]

            if scores_verified:
                goals = period_goals[period]
                event["period_score"] = (
                    f"{goals['home']}:{goals['away']}"
                )

            last_period = period

        if scores_verified and "_running_score" in event:
            event["goal_score"] = event["_running_score"]

        event.pop("_running_score", None)
        event.pop("_period", None)

    return result


def _stats_dict(row):
    result = {}

    for item in (
        row.get("statistics")
        or []
    ):
        if not isinstance(item, dict):
            continue

        name = item.get("type")

        if name:
            result[name] = item.get("value")

    return result


def _team_row(
    rows,
    side,
    match,
    team_ids,
):
    expected_id = team_ids.get(
        match.home_team_id
        if side == "home"
        else match.away_team_id
    )

    expected_name = (
        match.home_team.name
        if side == "home"
        else match.away_team.name
    )

    for row in rows:
        if not isinstance(row, dict):
            continue

        team = row.get("team") or {}

        row_id = team.get("id")

        if (
            row_id is not None
            and expected_id is not None
            and str(row_id) == expected_id
        ):
            return row

        if (
            (team.get("name") or "")
            .strip()
            .casefold()
            == expected_name.strip().casefold()
        ):
            return row

    return None


def _numeric(value):
    if value is None:
        return None

    if isinstance(
        value,
        (int, float),
    ):
        return float(value)

    text = (
        str(value)
        .strip()
        .replace("%", "")
        .replace(",", ".")
    )

    try:
        return float(text)
    except ValueError:
        return None


def _build_statistics(
    rows,
    match,
    team_ids,
):
    home_row = _team_row(
        rows,
        "home",
        match,
        team_ids,
    )

    away_row = _team_row(
        rows,
        "away",
        match,
        team_ids,
    )

    home_stats = (
        _stats_dict(home_row)
        if home_row
        else {}
    )

    away_stats = (
        _stats_dict(away_row)
        if away_row
        else {}
    )

    result = []

    for api_name, label in STAT_METRICS:
        home = home_stats.get(api_name)
        away = away_stats.get(api_name)

        if home is None and away is None:
            continue

        home_num = _numeric(home)
        away_num = _numeric(away)

        home_share = None
        away_share = None

        if (
            home_num is not None
            and away_num is not None
            and home_num + away_num > 0
        ):
            total = home_num + away_num

            home_share = round(
                home_num / total * 100,
                1,
            )

            away_share = round(
                away_num / total * 100,
                1,
            )

        result.append(
            {
                "key": api_name,
                "label": label,
                "home": (
                    home
                    if home is not None
                    else "—"
                ),
                "away": (
                    away
                    if away is not None
                    else "—"
                ),
                "home_share": home_share,
                "away_share": away_share,
            }
        )

    return result


def _promiedos_statistics_fallback(match):
    """Read provider-labeled projected statistics; never fake API provenance."""
    row = (
        RawMatchData.objects.filter(
            match=match, provider="promiedos", data_type="statistics",
        )
        .order_by("-fetched_at", "-pk")
        .first()
    )
    if row is None or not isinstance(row.data, dict):
        return [], None
    source = row.data.get("_source")
    if not isinstance(source, dict):
        return [], None
    if (
        source.get("provider") != "promiedos"
        or source.get("normalizer") != "promiedos_statistics_bridge_v1"
        or type(source.get("snapshot_id")) is not int
    ):
        return [], None
    observed = parse_datetime(str(source.get("snapshot_fetched_at") or ""))
    if observed is None or timezone.is_naive(observed) or observed > timezone.now():
        return [], None
    if (match.status or "").lower() == "live" and observed < timezone.now() - timedelta(minutes=12):
        return [], None
    candidate = _response(row)
    if len(candidate) != 2:
        return [], None
    # The projection is prepared only from a verified source identity,
    # normalized to the exact canonical team names and numeric metrics.
    stats = _build_statistics(candidate, match, {})
    return stats, observed if stats else None


def _player_photo_map(rows):
    result = {}

    for team_row in rows:
        if not isinstance(team_row, dict):
            continue

        for item in team_row.get("players") or []:
            if not isinstance(item, dict):
                continue

            player = item.get("player") or {}
            photo = player_photo_url(
                player.get("id"),
                player.get("photo"),
            )

            if not photo:
                continue

            if player.get("id") is not None:
                result[("id", str(player["id"]))] = photo

            name = str(player.get("name") or "").strip().casefold()
            if name:
                result[("name", name)] = photo

    return result


def _player_list(row, key, photos=None, nationalities=None, *, api_player_ids=False):
    if not row:
        return []

    result = []

    for item in (
        row.get(key)
        or []
    ):
        if not isinstance(item, dict):
            continue

        player = item.get("player") or {}
        player_id = player.get("id")
        player_name = player.get("name") or "—"
        photo = None

        if photos:
            if player_id is not None:
                photo = photos.get(("id", str(player_id)))

        # Never assign a portrait by name across both competing teams.
        # The exact ID or native-API fallback below is sufficient.

        # Only original API-Football lineups carry API-native player IDs.
        # Verified fallback lineups from other providers MUST NOT get an
        # API-Sports photo generated from an unrelated provider-native ID.
        if not photo and api_player_ids:
            photo = player_photo_url(player_id)

        # Exact API player ID within the same verified club roster.
        # No name-based nationality matching or club-country inference.
        citizenship = (
            country_code(player.get("nationality"))
            or (nationalities or {}).get(str(player_id), "")
        )
        result.append(
            {
                "id": player_id,
                "name": player_name,
                "number": player.get("number"),
                "pos": player.get("pos") or "",
                "grid": player.get("grid") or "",
                "photo": photo,
                "nationality": citizenship,
                "nationality_flag": nationality_flag(citizenship),
            }
        )

    return result


def _shared_pitch_players(home_lineup, away_lineup):
    result = []

    for side, lineup in (("home", home_lineup), ("away", away_lineup)):
        if not lineup:
            continue

        for player in lineup.get("pitch_players") or []:
            formation_progress = float(player["pitch_y"]) / 100
            pitch_x = (
                5 + formation_progress * 42
                if side == "home"
                else 95 - formation_progress * 42
            )
            result.append(
                {
                    **player,
                    "side": side,
                    "pitch_x": round(pitch_x, 2),
                    "pitch_y": player["pitch_x"],
                }
            )

    return result


def _pitch_players(players):
    """Return only provider-positioned players, without guessing coordinates."""
    parsed = []

    for player in players:
        grid = str(player.get("grid") or "").strip()

        try:
            row_text, column_text = grid.split(":", 1)
            row = int(row_text)
            column = int(column_text)
        except (TypeError, ValueError):
            continue

        if row < 1 or column < 1:
            continue

        parsed.append((player, row, column))

    if not parsed:
        return []

    max_row = max(row for _player, row, _column in parsed)
    row_widths = {}

    for _player, row, column in parsed:
        row_widths[row] = max(row_widths.get(row, 0), column)

    result = []

    for player, row, column in parsed:
        width = row_widths[row]
        x = round(column / (width + 1) * 100, 2)
        y = (
            50.0
            if max_row == 1
            else round(8 + (row - 1) / (max_row - 1) * 84, 2)
        )
        result.append({**player, "pitch_x": x, "pitch_y": y})

    return result


def _lineup_substitutions(event_rows, side, match, team_ids):
    result = []

    for event in event_rows:
        if not isinstance(event, dict):
            continue

        event_type = str(event.get("type") or "").strip().casefold()
        if event_type not in {"subst", "substitution"}:
            continue

        if _event_side(event, match, team_ids) != side:
            continue

        player = event.get("player") or {}
        assist = event.get("assist") or {}
        player_out = player.get("name") or ""
        player_in = assist.get("name") or ""

        if not player_out and not player_in:
            continue

        result.append(
            {
                "minute": _event_minute(event),
                "player_out": player_out,
                "player_in": player_in,
            }
        )

    result.sort(key=lambda item: item["minute"])
    return result




NORMALIZED_STAT_METRICS = (
    (
        "xG",
        "home_xg",
        "away_xg",
        "number",
    ),
    (
        _("Владение"),
        "home_possession",
        "away_possession",
        "percent",
    ),
    (
        _("Удары"),
        "home_shots",
        "away_shots",
        "number",
    ),
    (
        _("Удары в створ"),
        "home_shots_on_goal",
        "away_shots_on_goal",
        "number",
    ),
    (
        _("Удары мимо"),
        "home_shots_off_goal",
        "away_shots_off_goal",
        "number",
    ),
    (
        _("Заблокированные удары"),
        "home_blocked_shots",
        "away_blocked_shots",
        "number",
    ),
    (
        _("Удары из штрафной"),
        "home_shots_inside_box",
        "away_shots_inside_box",
        "number",
    ),
    (
        _("Удары из-за штрафной"),
        "home_shots_outside_box",
        "away_shots_outside_box",
        "number",
    ),
    (
        _("Угловые"),
        "home_corners",
        "away_corners",
        "number",
    ),
    (
        _("Офсайды"),
        "home_offsides",
        "away_offsides",
        "number",
    ),
    (
        _("Фолы"),
        "home_fouls",
        "away_fouls",
        "number",
    ),
    (
        _("Жёлтые карточки"),
        "home_yellow_cards",
        "away_yellow_cards",
        "number",
    ),
    (
        _("Красные карточки"),
        "home_red_cards",
        "away_red_cards",
        "number",
    ),
    (
        _("Сейвы"),
        "home_goalkeeper_saves",
        "away_goalkeeper_saves",
        "number",
    ),
    (
        _("Передачи"),
        "home_passes",
        "away_passes",
        "number",
    ),
    (
        _("Точные передачи"),
        "home_passes_accurate",
        "away_passes_accurate",
        "number",
    ),
    (
        _("Точность передач"),
        "home_passes_pct",
        "away_passes_pct",
        "percent",
    ),
)


def _format_normalized_stat(
    value,
    value_type,
):
    if value is None:
        return "—"

    if value_type == "percent":
        number = float(value)

        if number.is_integer():
            return f"{int(number)}%"

        return f"{number:.1f}%"

    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))

        return f"{value:.2f}".rstrip("0").rstrip(".")

    return str(value)


def _build_normalized_statistics(match):
    """
    Full-time statistics fallback for completed matches.

    MatchStatistics is the normalized historical/product-ready
    representation. RawMatchData remains the source of truth.
    """

    candidates = (
        MatchStatistics.objects
        .filter(
            match=match,
        )
        .order_by(
            "-id"
        )
    )

    stats = None

    metric_fields = [
        home_field
        for (
            _label,
            home_field,
            _away_field,
            _value_type,
        )
        in NORMALIZED_STAT_METRICS
    ] + [
        away_field
        for (
            _label,
            _home_field,
            away_field,
            _value_type,
        )
        in NORMALIZED_STAT_METRICS
    ]

    # Prefer API-Football, but never choose a normalized
    # row which exists only structurally and contains no
    # actual football statistics.
    ordered = list(candidates)

    ordered.sort(
        key=lambda row: (
            row.provider != API_FOOTBALL,
            -row.id,
        )
    )

    for candidate in ordered:
        if any(
            getattr(
                candidate,
                field,
                None,
            )
            is not None
            for field in metric_fields
        ):
            stats = candidate
            break

    if stats is None:
        return []

    result = []

    for (
        label,
        home_field,
        away_field,
        value_type,
    ) in NORMALIZED_STAT_METRICS:

        home = getattr(
            stats,
            home_field,
            None,
        )

        away = getattr(
            stats,
            away_field,
            None,
        )

        if (
            home is None
            and away is None
        ):
            continue

        home_num = _numeric(home)
        away_num = _numeric(away)

        home_share = None
        away_share = None

        if (
            home_num is not None
            and away_num is not None
            and home_num + away_num > 0
        ):
            total = (
                home_num
                + away_num
            )

            home_share = round(
                home_num
                / total
                * 100,
                1,
            )

            away_share = round(
                away_num
                / total
                * 100,
                1,
            )

        result.append(
            {
                "key": home_field,
                "label": label,
                "home": (
                    _format_normalized_stat(
                        home,
                        value_type,
                    )
                ),
                "away": (
                    _format_normalized_stat(
                        away,
                        value_type,
                    )
                ),
                "home_share": home_share,
                "away_share": away_share,
            }
        )

    return result


def _build_lineup(
    rows,
    side,
    match,
    team_ids,
    event_rows,
    photos,
    nationalities=None,
    *,
    api_player_ids=False,
):
    row = _team_row(
        rows,
        side,
        match,
        team_ids,
    )

    if not row:
        return None

    coach = row.get("coach") or {}
    team = row.get("team") or {}

    starters = _player_list(
        row,
        "startXI",
        photos,
        nationalities,
        api_player_ids=api_player_ids,
    )

    return {
        "team": team.get("name") or "",
        "formation": row.get("formation") or "",
        "api_player_ids": bool(api_player_ids),
        "coach": coach.get("name") or "",
        "start": starters,
        "pitch_players": _pitch_players(starters),
        "subs": _player_list(
            row,
            "substitutes",
            photos,
            nationalities,
            api_player_ids=api_player_ids,
        ),
        "substitutions": _lineup_substitutions(
            event_rows,
            side,
            match,
            team_ids,
        ),
    }


def _ukraine_second_group_key(value):
    """Recognize explicit A/B group tags; never infer a group from rank/order."""
    match = re.search(
        r"(?:^|\W)(?:group|група|группа)\s*[-:]?\s*([abаб])(?=\W|$)",
        str(value or "").casefold(),
    )
    if not match:
        return None
    return {"a": "A", "а": "A", "b": "B", "б": "B"}[match.group(1)]


def _ukraine_second_group_label(key):
    language = str(get_language() or "ru").split("-", 1)[0].lower()
    prefix = {"ru": "Группа", "uk": "Група", "en": "Group"}.get(language, "Group")
    return f"{prefix} {'А' if key == 'A' and language != 'en' else 'Б' if key == 'B' and language != 'en' else key}"


# Verified from the PFL 2026/27 Group A/B squad lists (pfl.ua/news/1714).
# Match the exact provider-facing club names already visible in the product.
# Never infer group identity from provider array order or table rank.
_UA_SECOND_2026_GROUP_NAMES = {
    "A": (
        "Bratslav", "Dnister", "Nyva Vinnytsia", "Podillya",
        "Vilkhivtsi", "Sambir-Nyva-2", "Skala 1911", "Dinaz", "Rukh Lviv",
    ),
    "B": (
        "Karbon Cherkasy", "Trostianets", "Avanhard Lozova", "Atlet Kyiv",
        "Poltava-2", "Rebel Kyiv", "Oleksandriya-2",
        "Metalurh Zaporizhzhia", "Penuel Kryvyi Rih",
    ),
}
_UA_SECOND_2026_GROUP_INDEX = {
    " ".join(name.casefold().split()): group
    for group, names in _UA_SECOND_2026_GROUP_NAMES.items()
    for name in names
}


def _verified_ua_second_2026_group(team_name):
    return _UA_SECOND_2026_GROUP_INDEX.get(" ".join(str(team_name or "").casefold().split()))


def _is_ua_second_2026_fixture(match):
    season = getattr(match, "season", None)
    return (
        ukrainian_division(match.tournament) == 2
        and str(getattr(season, "name", "") or "").startswith("2026")
    )


def _known_ua_second_2026_avanhard_provider_gap(row):
    """Narrowly observed blank Avanhard identity in an older 336/2026 snapshot."""
    team = row.get("team") or {}
    all_stats = row.get("all") or {}
    goals = all_stats.get("goals") or {}
    return (
        not team.get("id") and not team.get("name")
        and row.get("rank") == 7
        and row.get("points") == 4
        and row.get("goalsDiff") == -3
        and all_stats.get("played") == 5
        and all_stats.get("win") == 1
        and all_stats.get("draw") == 1
        and all_stats.get("lose") == 3
        and goals.get("for") == 4
        and goals.get("against") == 7
    )


def _provider_ukraine_second_groups(provider_groups, *, verified_2026=False):
    """Use explicit row groups or exact, season-scoped PFL verified membership.

    Provider snapshots can contain two groups of ranked teams whose row
    'group' reads only 'Second League'. Groups can also be flattened into
    one 18-team list. In both cases, roster verification is required rather
    than assuming first list=A or first rank reset=A.
    """
    assigned = {"A": [], "B": []}
    seen_ids = set()
    for group in provider_groups:
        if not isinstance(group, list):
            continue
        for row in group:
            if not isinstance(row, dict):
                continue
            team = row.get("team") or {}
            explicit = _ukraine_second_group_key(row.get("group"))
            verified = _verified_ua_second_2026_group(team.get("name")) if verified_2026 else None
            if verified_2026 and _known_ua_second_2026_avanhard_provider_gap(row):
                verified = "B"
            if explicit and verified and explicit != verified:
                return None
            key = explicit or verified
            if key is None:
                return None
            identity = team.get("id")
            if identity is not None:
                identity = str(identity)
                if identity in seen_ids:
                    return None
                seen_ids.add(identity)
            assigned[key].append(row)
    return assigned if any(assigned.values()) else None


def _build_canonical_standings(match, team_ids, empty, *, selected_group=None):
    if ukrainian_division(match.tournament) == 2 and selected_group is None:
        sections = []
        for key in ("A", "B"):
            result = _build_canonical_standings(
                match, team_ids, empty, selected_group=key,
            )
            if result["available"]:
                sections.append({
                    "key": key,
                    "label": _ukraine_second_group_label(key),
                    "rows": result["rows"],
                })
        if not sections:
            return empty
        return {
            "available": True,
            "rows": [row for section in sections for row in section["rows"]],
            "display_groups": sections,
            "group": "",
            "league_name": match.tournament.name,
            "updated_at": None,
            "source": "canonical_results",
        }

    tournament_meta = (match.tournament.raw_data or {}).get("api_football") or {}
    target_round = _fixture_round(match)
    group_match = re.match(r"^(group\s+[^-]+)", target_round, flags=re.IGNORECASE)
    group_name = group_match.group(1).strip() if group_match else ""

    if (
        _is_knockout_round(target_round)
        or (tournament_meta.get("standings") is not True and not group_name)
    ):
        return empty
    fixtures = (
        Match.objects
        .filter(
            tournament=match.tournament,
            season=match.season,
            status__iexact="finished",
            home_score__isnull=False,
            away_score__isnull=False,
        )
        .select_related("home_team", "away_team")
        .order_by("start_timestamp", "pk")
    )

    if selected_group is not None:
        def belongs_to_group(fixture):
            round_name = _fixture_round(fixture)
            if _is_knockout_round(round_name):
                return False
            explicit = _ukraine_second_group_key(round_name)
            if explicit:
                return explicit == selected_group
            if not _is_ua_second_2026_fixture(fixture):
                return False
            home_group = _verified_ua_second_2026_group(fixture.home_team.name)
            away_group = _verified_ua_second_2026_group(fixture.away_team.name)
            return home_group == away_group == selected_group

        fixtures = [
            fixture for fixture in fixtures if belongs_to_group(fixture)
        ]
    elif group_name:
        fixtures = [
            fixture
            for fixture in fixtures
            if _fixture_round(fixture).casefold().startswith(group_name.casefold())
        ]
    else:
        fixtures = [fixture for fixture in fixtures if not _is_knockout_round(_fixture_round(fixture))]

    if not fixtures:
        return empty

    totals = {}

    def row(team):
        return totals.setdefault(
            team.pk,
            {
                "team": team,
                "played": 0,
                "win": 0,
                "draw": 0,
                "lose": 0,
                "goals_for": 0,
                "goals_against": 0,
                "points": 0,
            },
        )

    for fixture in fixtures:
        home = row(fixture.home_team)
        away = row(fixture.away_team)
        home["played"] += 1
        away["played"] += 1
        home["goals_for"] += fixture.home_score
        home["goals_against"] += fixture.away_score
        away["goals_for"] += fixture.away_score
        away["goals_against"] += fixture.home_score
        if fixture.home_score > fixture.away_score:
            home["win"] += 1
            home["points"] += 3
            away["lose"] += 1
        elif fixture.home_score < fixture.away_score:
            away["win"] += 1
            away["points"] += 3
            home["lose"] += 1
        else:
            home["draw"] += 1
            away["draw"] += 1
            home["points"] += 1
            away["points"] += 1

    identities = {
        row.team_id: row
        for row in ExternalTeamId.objects.filter(
            provider=API_FOOTBALL,
            team_id__in=totals,
        ).select_related("team")
    }
    ordered = sorted(
        totals.values(),
        key=lambda item: (
            -item["points"],
            -(item["goals_for"] - item["goals_against"]),
            -item["goals_for"],
            item["team"].name.casefold(),
        ),
    )
    rows = []

    for rank, item in enumerate(ordered, start=1):
        team = item.pop("team")
        identity = identities.get(team.pk)
        api_data = (team.raw_data or {}).get("api_football", {})
        external_id = identity.external_id if identity else api_data.get("id")
        rows.append(
            {
                "rank": rank,
                "team_id": external_id,
                "team_name": team.name,
                "team_display_name": localize_entity_name(team, "team"),
                "team_logo": team_logo_url(
                    external_id,
                    team_id=team.pk,
                    raw_logo_url=api_data.get("logo"),
                    country_code=team.country_code,
                    is_national=api_data.get("national") is True,
                    pfl_raw_data=team.raw_data,
                ) or "",
                **item,
                "goal_diff": item["goals_for"] - item["goals_against"],
                "form": [],
                "description": "",
                "group": group_name,
                "is_match_team": team.pk in {match.home_team_id, match.away_team_id},
            }
        )

    return {
        "available": True,
        "rows": rows,
        "display_groups": [{
            "key": selected_group or "",
            "label": _ukraine_second_group_label(selected_group) if selected_group else "",
            "rows": rows,
        }],
        "group": group_name,
        "league_name": match.tournament.name,
        "updated_at": None,
        "source": "canonical_results",
    }





def _provider_rank_reset_sections(rows):
    """Recognize only unambiguous, consecutive provider rank restarts.

    Distinct 1..N ranking runs are separate *tables*. The rank alone
    cannot establish official group names or club membership beyond the
    consecutive rows as delivered by the source.
    """
    starts = [
        index for index, row in enumerate(rows)
        if type(row.get("rank")) is int and row["rank"] == 1
    ]
    if len(starts) < 2 or starts[0] != 0:
        return None
    ends = starts[1:] + [len(rows)]
    segments = [rows[start:end] for start, end in zip(starts, ends)]
    if any(
        len(segment) < 2
        or [row.get("rank") for row in segment] != list(range(1, len(segment) + 1))
        for segment in segments
    ):
        return None
    return segments


def _provider_standings_sections(provider_groups):
    """Preserve named provider groups and nested tables without inventing ranks.

    API-Football may supply separate standings arrays or a single flattened
    array of rows with distinct group labels. Retain row order, group
    membership and source statistics. If arrays are distinct but no reliable
    group label exists, show neutral Table 1 / Table 2 headings, never
    fabricated Group A/B identities.
    """
    sections = []
    for provider_group in provider_groups:
        if not isinstance(provider_group, list):
            continue
        valid_rows = [row for row in provider_group if isinstance(row, dict)]
        if not valid_rows:
            continue
        labels = {
            " ".join(str(row.get("group") or "").split()).casefold()
            for row in valid_rows if str(row.get("group") or "").strip()
        }
        if len(labels) <= 1:
            # Some stored group-stage snapshots have every team in a single
            # outer list with no group marker but ranks 1..N restarting.
            # Distinct complete rank sequences are safe to show as neutral
            # tables; incomplete or tied rankings are deliberately not split.
            rank_segments = _provider_rank_reset_sections(valid_rows)
            if rank_segments is not None:
                sections.extend({
                    "raw_label": "",
                    "rows": segment,
                } for segment in rank_segments)
                continue
            source_label = next(
                (
                    " ".join(str(row.get("group") or "").split())
                    for row in valid_rows if str(row.get("group") or "").strip()
                ),
                "",
            )
            sections.append({"raw_label": source_label, "rows": valid_rows})
            continue

        # An outer list with several source labels is a flattened collection
        # of groups. Unlabelled rows remain isolated rather than guessed.
        buckets = {}
        for row in valid_rows:
            raw_label = " ".join(str(row.get("group") or "").split())
            key = raw_label.casefold()
            if key not in buckets:
                buckets[key] = {"raw_label": raw_label, "rows": []}
            buckets[key]["rows"].append(row)
        sections.extend(buckets.values())

    if not sections:
        return []

    language = str(get_language() or "ru").split("-", 1)[0].lower()
    group_prefix = {"ru": "Группа", "uk": "Група", "en": "Group"}.get(language, "Group")
    table_prefix = {"ru": "Таблица", "uk": "Таблиця", "en": "Table"}.get(language, "Table")
    label_occurrences = {}
    for section in sections:
        key = section["raw_label"].casefold()
        if key:
            label_occurrences[key] = label_occurrences.get(key, 0) + 1

    result = []
    for index, section in enumerate(sections, start=1):
        raw_label = section["raw_label"]
        if len(sections) == 1:
            label = ""
        elif raw_label and label_occurrences.get(raw_label.casefold()) == 1:
            group_match = re.match(r"^group\s*[-:]?\s+(.+)$", raw_label, re.IGNORECASE)
            label = f"{group_prefix} {group_match.group(1)}" if group_match else raw_label
        else:
            label = f"{table_prefix} {index}"
        result.append({
            "key": f"provider-{index}",
            "label": label,
            "rows": section["rows"],
        })
    return result


def _build_standings_raw(
    match,
    team_ids,
):
    stored = (
        TournamentStandings.objects
        .filter(
            tournament=match.tournament,
            season=match.season,
            provider=API_FOOTBALL,
        )
        .order_by(
            "-fetched_at",
            "-id",
        )
        .first()
    )

    empty = {
        "available": False,
        "rows": [],
        "display_groups": [],
        "group": "",
        "league_name": (
            match.tournament.name
        ),
        "updated_at": None,
        "source": None,
    }

    if stored is None:
        return _build_canonical_standings(match, team_ids, empty)

    data = stored.data

    if not isinstance(data, dict):
        empty["updated_at"] = (
            stored.fetched_at
        )
        return _build_canonical_standings(match, team_ids, empty)

    response = data.get("response")

    if (
        not isinstance(response, list)
        or not response
    ):
        empty["updated_at"] = (
            stored.fetched_at
        )
        return _build_canonical_standings(match, team_ids, empty)

    league = (
        response[0].get("league")
        or {}
    )

    groups = (
        league.get("standings")
        or []
    )

    if not isinstance(groups, list):
        groups = []

    home_external = team_ids.get(
        match.home_team_id
    )

    away_external = team_ids.get(
        match.away_team_id
    )

    target_ids = {
        str(value)
        for value in (
            home_external,
            away_external,
        )
        if value is not None
    }

    # Keep all source groups; a match-specific selection hid the other
    # tables, while the previous generic renderer lost the group boundaries.
    provider_sections = _provider_standings_sections(groups)
    if not provider_sections:
        empty["updated_at"] = stored.fetched_at
        return _build_canonical_standings(match, team_ids, empty)

    display_pairs = [
        (section["key"], row)
        for section in provider_sections
        for row in section["rows"]
    ]
    if ukrainian_division(match.tournament) == 2:
        verified_2026 = (
            _is_ua_second_2026_fixture(match)
            and str(stored.league_external_id) == "336"
            and str(stored.season_external_id).rsplit(":", 1)[-1] == "2026"
        )
        grouped = _provider_ukraine_second_groups(
            groups, verified_2026=verified_2026,
        )
        if grouped is None:
            # A single merged table would be scientifically incorrect.
            return _build_canonical_standings(match, team_ids, empty)
        display_pairs = [
            (key, row)
            for key in ("A", "B")
            for row in grouped[key]
        ]

    selected_provider_ids = {
        str((row.get("team") or {}).get("id"))
        for _, row in display_pairs
        if (
            isinstance(row, dict)
            and (row.get("team") or {}).get("id") is not None
        )
    }
    canonical_logo_identities = {
        str(identity.external_id): identity
        for identity in (
            ExternalTeamId.objects
            .filter(
                provider=API_FOOTBALL,
                external_id__in=selected_provider_ids,
            )
            .select_related("team")
        )
    }

    rows = []

    for division_key, row in display_pairs:
        if not isinstance(row, dict):
            continue

        team = row.get("team") or {}

        # MAGICSCORE_STANDINGS_PROVIDER_CORRECTION
        # API-Football league 336 / season 2026 currently
        # returns one Group B row with a completely null
        # team identity. Keep raw provider data untouched;
        # apply only this narrowly verified presentation fix.
        if (
            not team.get("id")
            and not team.get("name")
        ):
            all_stats = row.get("all") or {}
            goals = all_stats.get("goals") or {}

            is_known_avanhard_gap = (
                str(stored.league_external_id) == "336"
                and str(stored.season_external_id).rsplit(":", 1)[-1] == "2026"
                and _known_ua_second_2026_avanhard_provider_gap(row)
            )

            if is_known_avanhard_gap:
                candidate_ids = list(
                    ExternalTeamId.objects
                    .filter(
                        provider=API_FOOTBALL,
                        team__name__icontains="Lozova",
                    )
                    .values_list(
                        "external_id",
                        flat=True,
                    )[:2]
                )

                external_id = (
                    candidate_ids[0]
                    if len(candidate_ids) == 1
                    else None
                )

                team = {
                    "id": external_id,
                    "name": "Avanhard Lozova",
                    "logo": None,
                }

        all_stats = row.get("all") or {}
        goals = (
            all_stats.get("goals")
            or {}
        )

        team_id = team.get("id")
        logo_identity = canonical_logo_identities.get(
            str(team_id)
        )

        form = str(
            row.get("form")
            or ""
        )

        rows.append(
            {
                "rank": row.get("rank"),
                "team_id": team_id,
                "team_name": (
                    team.get("name")
                    or "—"
                ),
                # Display only: use verified provider identity when it exists.
                # Never alter the raw provider name or native Team ID.
                "team_display_name": localize_entity_name(
                    logo_identity.team if logo_identity else (
                        team.get("name") or "—"
                    ),
                    "team",
                ),
                "team_logo": (
                    team_logo_url(
                        team_id,
                        team_id=(
                            logo_identity.team_id
                            if logo_identity
                            else None
                        ),
                        raw_logo_url=(
                            (
                                logo_identity.team.raw_data
                                or {}
                            )
                            .get("api_football", {})
                            .get("logo")
                            if logo_identity
                            else None
                        ),
                        country_code=(
                            logo_identity.team.country_code
                            if logo_identity else ""
                        ),
                        is_national=(
                            (logo_identity.team.raw_data or {})
                            .get("api_football", {})
                            .get("national") is True
                            if logo_identity else False
                        ),
                        pfl_raw_data=(
                            logo_identity.team.raw_data
                            if logo_identity else None
                        ),
                    )
                    or ""
                ),
                "played": (
                    all_stats.get("played")
                ),
                "win": (
                    all_stats.get("win")
                ),
                "draw": (
                    all_stats.get("draw")
                ),
                "lose": (
                    all_stats.get("lose")
                ),
                "goals_for": (
                    goals.get("for")
                ),
                "goals_against": (
                    goals.get("against")
                ),
                "goal_diff": (
                    row.get("goalsDiff")
                ),
                "points": (
                    row.get("points")
                ),
                "form": list(
                    form[-5:]
                ),
                "description": (
                    row.get("description")
                    or ""
                ),
                "group": (
                    row.get("group")
                    or ""
                ),
                "division_group": division_key,
                "is_match_team": (
                    str(team_id)
                    in target_ids
                ),
            }
        )

    display_groups = []
    if ukrainian_division(match.tournament) == 2:
        for key in ("A", "B"):
            members = [row for row in rows if row.get("division_group") == key]
            if members:
                display_groups.append({
                    "key": key,
                    "label": _ukraine_second_group_label(key),
                    "rows": members,
                })
    else:
        # One actual HTML table per saved source section, keeping ranks and
        # statistics verbatim (and the existing match-team row highlight).
        display_groups = [
            {
                "key": section["key"],
                "label": section["label"],
                "rows": [
                    row for row in rows
                    if row.get("division_group") == section["key"]
                ],
            }
            for section in provider_sections
            if any(row.get("division_group") == section["key"] for row in rows)
        ]

    group_name = ""

    if rows:
        group_name = (
            rows[0].get("group")
            or ""
        )

    return {
        "available": bool(rows),
        "rows": rows,
        "display_groups": display_groups,
        "group": group_name if len(display_groups) == 1 else "",
        "league_name": (
            league.get("name")
            or match.tournament.name
        ),
        "updated_at": (
            stored.fetched_at
        ),
        "source": "provider",
    }


# Approved exact names from official PFL 2A/2B JSON and PFL participant lists.
# Group-scoped mapping avoids assigning a generic club nickname across leagues.
_UA_PFL_2026_NAMES = {
    "A": {
        "брацлав": "Bratslav",
        "дністер": "Dnister",
        "нива": "Nyva Vinnytsia", "нива вінниця": "Nyva Vinnytsia",
        "поділля": "Podillya",
        "вільхівці": "Vilkhivtsi", "ск вільхівці": "Vilkhivtsi",
        "самбір-нива-2": "Sambir-Nyva-2",
        "скала 1911": "Skala 1911", "скала": "Skala 1911",
        "діназ": "Dinaz",
        "рух": "Rukh Lviv", "рух львів": "Rukh Lviv",
    },
    "B": {
        "карбон": "Karbon Cherkasy", "карбон черкаси": "Karbon Cherkasy",
        "тростянець": "Trostianets",
        "авангард": "Avanhard Lozova", "авангард лозова": "Avanhard Lozova",
        "атлет": "Atlet Kyiv", "атлет київ": "Atlet Kyiv",
        "полтава-2": "Poltava-2", "ск полтава-2": "Poltava-2",
        "ребел": "Rebel Kyiv", "ребел київ": "Rebel Kyiv",
        "олександрія-2": "Oleksandriya-2",
        "металург": "Metalurh Zaporizhzhia",
        "металург запоріжжя": "Metalurh Zaporizhzhia",
        "пенуел": "Penuel Kryvyi Rih", "пенуел кривий ріг": "Penuel Kryvyi Rih",
    },
}


def _saved_pfl_second_2026_standings(match):
    """Read already stored PFL Official A/B standings. No HTTP and no writes.

    Only accept a recent pair of complete 9-team snapshots with validated
    native IDs, exact official group names, and actual numeric statistics.
    """
    from provider_data.models import ProviderRawSnapshot

    now = timezone.now()
    found = []
    for key, endpoint in (
        ("A", "/standing-json-tv/2a"),
        ("B", "/standing-json-tv/2b"),
    ):
        snap = (
            ProviderRawSnapshot.objects
            .filter(
                provider__slug="pfl_official",
                capability="standings",
                endpoint=endpoint,
                semantic_status="success",
                fetched_at__gte=now - timedelta(days=21),
                fetched_at__lte=now,
            )
            .order_by("-fetched_at", "-pk")
            .first()
        )
        if snap is None or not isinstance(snap.payload, list) or len(snap.payload) != 9:
            return None
        group = []
        seen_ids = set()
        seen_names = set()
        for source in snap.payload:
            if not isinstance(source, dict):
                return None
            raw_name = " ".join(str(source.get("team") or "").casefold().split())
            canonical = _UA_PFL_2026_NAMES[key].get(raw_name)
            native_id = str(source.get("teamId") or "")
            if (
                not canonical or canonical in seen_names
                or not native_id.isdecimal() or int(native_id) <= 0
                or native_id in seen_ids
            ):
                return None
            seen_names.add(canonical)
            seen_ids.add(native_id)

            numbers = {}
            for source_field, result_field in (
                ("position", "rank"), ("matches", "played"),
                ("wins", "win"), ("draws", "draw"),
                ("losses", "lose"), ("goalsFor", "goals_for"),
                ("goalsAgainst", "goals_against"), ("goalDiff", "goal_diff"),
                ("points", "points"),
            ):
                value = source.get(source_field)
                # Official JSON sometimes serializes integer counts as
                # decimal strings. Only exact integers are accepted.
                if isinstance(value, bool):
                    return None
                if isinstance(value, str) and re.fullmatch(r"-?[0-9]+", value.strip()):
                    value = int(value.strip())
                if type(value) is not int or (
                    value < 0 and source_field != "goalDiff"
                ):
                    return None
                numbers[result_field] = value
            if not 1 <= numbers["rank"] <= 9:
                return None
            if numbers["played"] != numbers["win"] + numbers["draw"] + numbers["lose"]:
                return None
            if numbers["goal_diff"] != numbers["goals_for"] - numbers["goals_against"]:
                return None

            raw_logo = str(source.get("logo") or "").strip()
            group_code = "2" + key.lower()
            candidate_logo = PFL_OFFICIAL_CLUB_LOGO_EXCEPTIONS.get(
                (group_code, native_id), raw_logo,
            )
            logo = (
                candidate_logo
                if official_pfl_logo_source(group_code, native_id, candidate_logo)
                else ""
            )
            highlight = (
                _verified_ua_second_2026_group(match.home_team.name) == key
                and match.home_team.name == canonical
            ) or (
                _verified_ua_second_2026_group(match.away_team.name) == key
                and match.away_team.name == canonical
            )
            group.append({
                "team_name": canonical,
                "team_display_name": localize_entity_name(canonical, "team"),
                "team_logo": logo,
                # PFL native teamId is NOT an API-Football team ID.
                "team_id": None,
                "pfl_team_id": native_id,
                "is_match_team": highlight,
                "division_group": key,
                "stats_verified": True,
                "form": [],
                "description": "",
                "group": _ukraine_second_group_label(key),
                **numbers,
            })
        if seen_names != set(_UA_SECOND_2026_GROUP_NAMES[key]):
            return None
        if set(row["rank"] for row in group) != set(range(1, 10)):
            return None
        group.sort(key=lambda row: row["rank"])
        found.append((key, snap.fetched_at, group))

    # Prevent publication of a pair captured at substantially different
    # dates: a merged table must represent a coherent source period.
    if abs((found[0][1] - found[1][1]).total_seconds()) > 86400:
        return None

    groups = [{
        "key": key,
        "label": _ukraine_second_group_label(key),
        "rows": group,
    } for key, _, group in found]
    rows = [row for item in groups for row in item["rows"]]
    as_of = min(item[1] for item in found)
    lang = str(get_language() or "ru").split("-", 1)[0].lower()
    label = {
        "ru": "Официальная таблица ПФЛ по состоянию на",
        "uk": "Офіційна таблиця ПФЛ станом на",
        "en": "Official PFL standings as of",
    }.get(lang, "Official PFL standings as of")
    return {
        "available": True, "rows": rows, "display_groups": groups,
        "group": "", "league_name": match.tournament.name,
        "updated_at": as_of, "source": "pfl_official_saved",
        "complete": True, "verified_stat_rows": 18,
        "partial_notice": f"{label} {timezone.localtime(as_of).strftime('%d.%m.%Y %H:%M')}",
    }



def _saved_pfl_first_2026_standings(match):
    """Official First League 2026/27, with no guessed canonical team mappings.

    Names and numeric rows are native PFL facts. Unknown team-ID crosswalks
    remain unset. Only a complete current-season snapshot may replace
    API-Football standings. Ordinary page rendering makes zero HTTP calls.
    """
    from provider_data.models import ProviderRawSnapshot

    now = timezone.now()
    snapshot = (
        ProviderRawSnapshot.objects.filter(
            provider__slug="pfl_official",
            capability="standings", endpoint="/standing-json-tv/1",
            semantic_status="success",
            fetched_at__gte=now - timedelta(hours=48),
            fetched_at__lte=now,
        ).order_by("-fetched_at", "-pk").first()
    )
    if snapshot is None or not isinstance(snapshot.payload, list) or len(snapshot.payload) != 16:
        return None

    seen_ids, seen_names, seen_ranks, rows = set(), set(), set(), []
    for raw in snapshot.payload:
        if not isinstance(raw, dict):
            return None
        native = str(raw.get("teamId") or "").strip()
        name = str(raw.get("team") or "").strip()
        normalized = " ".join(name.casefold().split())
        if (not native.isdecimal() or int(native) <= 0
                or native in seen_ids or not normalized or normalized in seen_names):
            return None
        seen_ids.add(native)
        seen_names.add(normalized)
        numbers = {}
        for original, key in (
            ("position", "rank"), ("matches", "played"),
            ("wins", "win"), ("draws", "draw"), ("losses", "lose"),
            ("goalsFor", "goals_for"), ("goalsAgainst", "goals_against"),
            ("goalDiff", "goal_diff"), ("points", "points"),
        ):
            value = raw.get(original)
            if isinstance(value, bool):
                return None
            if isinstance(value, str) and re.fullmatch(r"-?[0-9]+", value.strip()):
                value = int(value.strip())
            if type(value) is not int or (value < 0 and key != "goal_diff"):
                return None
            numbers[key] = value
        rank = numbers["rank"]
        if (not 1 <= rank <= 16 or rank in seen_ranks
                or numbers["played"] != numbers["win"] + numbers["draw"] + numbers["lose"]
                or numbers["goal_diff"] != numbers["goals_for"] - numbers["goals_against"]
                or numbers["points"] > 3 * numbers["win"] + numbers["draw"]):
            return None
        seen_ranks.add(rank)
        rows.append({
            "team_name": name,
            "team_display_name": localize_entity_name(name, "team"),
            "team_logo": "",
            "team_id": None, "pfl_team_id": native,
            "is_match_team": False,
            "stats_verified": True,
            "form": [], "description": "", "group": "",
            **numbers,
        })
    if seen_ranks != set(range(1, 17)):
        return None
    rows.sort(key=lambda row: row["rank"])
    language = str(get_language() or "ru").split("-", 1)[0].lower()
    notice = {
        "ru": "Официальная таблица ПФЛ по состоянию на",
        "uk": "Офіційна таблиця ПФЛ станом на",
        "en": "Official PFL standings as of",
    }.get(language, "Official PFL standings as of")
    return {
        "available": True, "rows": rows,
        "display_groups": [{"key": "", "label": "", "rows": rows}],
        "group": "", "league_name": match.tournament.name,
        "updated_at": snapshot.fetched_at,
        "source": "pfl_official_saved",
        "complete": True, "verified_stat_rows": 16,
        "partial_notice": f"{notice} {timezone.localtime(snapshot.fetched_at).strftime('%d.%m.%Y %H:%M')}",
    }


def _decorate_ua_second_2026_team_media(result):
    """Show published RU/UK names + verified PFL group logo (no guessed crests).

    Match canonical Team by its *exact* name only if the name is unique.
    PFL native logo is usable only when it has a corroborated team/group
    signature in Team.raw_data. Complete official snapshots already carry
    validated PFL-native crests and do not need this fallback.
    """
    from football.models import Team

    groups = result.get("display_groups") or []
    names = {
        row.get("team_name")
        for group in groups
        for row in group.get("rows", ())
        if isinstance(row, dict) and row.get("team_name")
    }
    lookup, duplicates = {}, set()
    for team in Team.objects.filter(name__in=names).only("id", "name", "raw_data"):
        if team.name in lookup:
            duplicates.add(team.name)
        else:
            lookup[team.name] = team

    for group in groups:
        for row in group.get("rows", ()):
            name = row.get("team_name") or ""
            row["team_display_name"] = localize_entity_name(name, "team")
            if row.get("team_logo") or name in duplicates:
                continue
            team = lookup.get(name)
            if team is None:
                continue
            verified = trusted_pfl_team_logo(team.raw_data)
            signature = (team.raw_data or {}).get("pfl_official_logo") or {}
            if verified and signature.get("group") == "2" + group["key"].lower():
                row["team_logo"] = verified
    return result


def _build_standings(match, team_ids):
    """Keep the 2026/27 PFL Second League A/B participant roster visible.

    Saved provider standings are authoritative when complete. If source
    coverage is partial, show verified participant identities with unknown
    statistics rather than presenting two observed teams as an entire league
    table. No network requests, fabricated matches, points, or ranks.
    """
    result = _build_standings_raw(match, team_ids)
    if (ukrainian_division(match.tournament) == 1
            and str(getattr(match.season, "name", "") or "").startswith("2026")):
        official_first = _saved_pfl_first_2026_standings(match)
        if official_first is not None:
            return official_first
    if not _is_ua_second_2026_fixture(match):
        return result

    roster = _UA_SECOND_2026_GROUP_NAMES
    original = result.get("rows") or []
    groups_by_name = {}
    safe_rows = {}
    for row in original:
        if not isinstance(row, dict):
            continue
        name = row.get("team_name") or ""
        group = _verified_ua_second_2026_group(name)
        if not group:
            continue
        # A row with an explicitly conflicting group is not trustworthy.
        labeled = row.get("division_group") or _ukraine_second_group_key(row.get("group"))
        if labeled and labeled != group:
            continue
        normalized = " ".join(name.casefold().split())
        if normalized in safe_rows:
            safe_rows.pop(normalized, None)
            groups_by_name[normalized] = "duplicate"
        elif groups_by_name.get(normalized) != "duplicate":
            safe_rows[normalized] = row
            groups_by_name[normalized] = group

    # One recorded fixture does not establish the current standings for
    # all nine members of a group. Only provider rows can supply standings
    # values; sparse canonical fallback remains informative elsewhere.
    trust_stats = result.get("source") == "provider"
    full = (
        trust_stats
        and len(safe_rows) == sum(len(x) for x in roster.values())
        and all(
            row.get("rank") is not None
            and row.get("points") is not None
            and row.get("played") is not None
            for row in safe_rows.values()
        )
    )
    # Prefer complete source tables, not a misleading canonical 1-2 row
    # aggregate. Saved PFL raw is offline, 2026-scoped and identity-checked.
    if not full:
        official = _saved_pfl_second_2026_standings(match)
        if official is not None:
            return _decorate_ua_second_2026_team_media(official)

    new_groups = []
    all_rows = []
    for key in ("A", "B"):
        members = []
        for name in roster[key]:
            normalized = " ".join(name.casefold().split())
            supplied = safe_rows.get(normalized) if trust_stats else None
            if supplied is not None:
                view = dict(supplied)
                if not full:
                    # A rank in a partial table cannot be treated as an
                    # official position among all participants.
                    view["rank"] = None
            else:
                view = {
                    "rank": None,
                    "team_id": None,
                    "team_name": name,
                    "team_display_name": localize_entity_name(name, "team"),
                    "team_logo": "",
                    "played": None,
                    "win": None,
                    "draw": None,
                    "lose": None,
                    "goals_for": None,
                    "goals_against": None,
                    "goal_diff": None,
                    "points": None,
                    "form": [],
                    "description": "",
                    "group": "",
                    "is_match_team": name in (
                        match.home_team.name, match.away_team.name,
                    ),
                }
            view["division_group"] = key
            view["stats_verified"] = supplied is not None
            members.append(view)
        if full:
            members.sort(key=lambda row: (row["rank"], row["team_name"]))
        new_groups.append({
            "key": key,
            "label": _ukraine_second_group_label(key),
            "rows": members,
        })
        all_rows.extend(members)

    language = str(get_language() or "ru").split("-", 1)[0].lower()
    partial_notes = {
        "ru": "Турнирная таблица неполная: неизвестные показатели обозначены «—».",
        "uk": "Турнірна таблиця неповна: невідомі показники позначено «—».",
        "en": "Standings data is incomplete; unknown statistics are shown as —.",
    }
    enriched = dict(result)
    enriched.update({
        "available": True,
        "rows": all_rows,
        "display_groups": new_groups,
        "group": "",
        "complete": full,
        "partial_notice": "" if full else partial_notes.get(language, partial_notes["en"]),
        "verified_stat_rows": len(safe_rows) if trust_stats else 0,
        "source": result.get("source") if full or trust_stats else "official_participants",
    })
    return _decorate_ua_second_2026_team_media(enriched)


def _build_h2h(match):
    # Finished meetings strictly before the current kickoff, not arbitrary
    # later results seen when a user visits a historical fixture.
    cutoff = min(match.start_timestamp, timezone.now())
    return list(
        Match.objects.filter(
            Q(home_team_id=match.home_team_id, away_team_id=match.away_team_id)
            | Q(home_team_id=match.away_team_id, away_team_id=match.home_team_id),
            start_timestamp__lt=cutoff,
            status__in=("finished", "FINISHED", "FT", "AET", "PEN"),
            home_score__isnull=False,
            away_score__isnull=False,
        )
        .exclude(pk=match.pk)
        .select_related("home_team", "away_team", "tournament")
        .order_by("-start_timestamp", "-pk")[:5]
    )


def _build_recent_team_form(match, team_id):
    """Last five verified FT games against ANY opponent, never the target."""
    cutoff = min(match.start_timestamp, timezone.now())
    fixtures = (
        Match.objects.filter(
            Q(home_team_id=team_id) | Q(away_team_id=team_id),
            start_timestamp__lt=cutoff,
            status__in=("finished", "FINISHED", "FT", "AET", "PEN"),
            home_score__isnull=False,
            away_score__isnull=False,
        )
        .exclude(pk=match.pk)
        .select_related("home_team", "away_team", "tournament")
        .order_by("-start_timestamp", "-pk")[:5]
    )
    rows = []
    for fixture in fixtures:
        at_home = fixture.home_team_id == team_id
        goals_for = fixture.home_score if at_home else fixture.away_score
        goals_against = fixture.away_score if at_home else fixture.home_score
        rows.append({
            "match": fixture,
            "opponent": fixture.away_team if at_home else fixture.home_team,
            "goals_for": goals_for,
            "goals_against": goals_against,
            "result": ("W" if goals_for > goals_against else
                       "L" if goals_for < goals_against else "D"),
            "at_home": at_home,
        })
    return rows


def _fixture_round(match):
    api_data = (match.raw_data or {}).get("api_football") or {}
    return str((api_data.get("league") or {}).get("round") or "").strip()


def _is_knockout_round(round_name):
    value = str(round_name or "").strip().casefold()
    if not value or any(token in value for token in ("regular season", "group", "league phase")):
        return False
    return bool(
        re.search(
            r"(?:final|semi|quarter|round of|knockout|play[- ]?off|preliminary|qualif|\bround\b)",
            value,
        )
    )


def _build_knockout_bracket(match):
    tournament_meta = (match.tournament.raw_data or {}).get("api_football") or {}
    if tournament_meta.get("standings") is not False and not _is_knockout_round(_fixture_round(match)):
        return {"available": False, "rounds": []}

    fixtures = list(
        Match.objects
        .filter(tournament=match.tournament, season=match.season)
        .select_related("home_team", "away_team")
        .order_by("start_timestamp", "pk")
    )
    round_fixtures = {}

    for fixture in fixtures:
        round_name = _fixture_round(fixture)
        if not _is_knockout_round(round_name):
            continue
        round_fixtures.setdefault(round_name, []).append(fixture)

    if not round_fixtures:
        return {"available": False, "rounds": []}

    team_ids = {
        team_id
        for fixture in fixtures
        for team_id in (fixture.home_team_id, fixture.away_team_id)
    }
    identities = {
        row.team_id: row
        for row in ExternalTeamId.objects.filter(
            provider=API_FOOTBALL,
            team_id__in=team_ids,
        ).select_related("team")
    }

    def logo(team):
        identity = identities.get(team.pk)
        api_data = (team.raw_data or {}).get("api_football", {})
        external_id = identity.external_id if identity else api_data.get("id")
        return team_logo_url(
            external_id,
            team_id=team.pk,
            raw_logo_url=api_data.get("logo"),
            country_code=team.country_code,
            is_national=api_data.get("national") is True,
            pfl_raw_data=team.raw_data,
        )

    rounds = []

    for round_name, rows in round_fixtures.items():
        grouped = {}
        for fixture in rows:
            key = tuple(sorted((fixture.home_team_id, fixture.away_team_id)))
            grouped.setdefault(key, []).append(fixture)

        pairings = []
        for legs in grouped.values():
            legs.sort(key=lambda fixture: (fixture.start_timestamp, fixture.pk))
            first = legs[0]
            home_score = away_score = None

            if all(leg.home_score is not None and leg.away_score is not None for leg in legs):
                home_score = 0
                away_score = 0
                for leg in legs:
                    if leg.home_team_id == first.home_team_id:
                        home_score += leg.home_score
                        away_score += leg.away_score
                    else:
                        home_score += leg.away_score
                        away_score += leg.home_score

            last_api_score = ((legs[-1].raw_data or {}).get("api_football") or {}).get("score") or {}
            penalties = last_api_score.get("penalty") or {}
            pairings.append(
                {
                    "home_team": first.home_team,
                    "away_team": first.away_team,
                    "home_logo": logo(first.home_team),
                    "away_logo": logo(first.away_team),
                    "home_score": home_score,
                    "away_score": away_score,
                    "home_penalties": penalties.get("home"),
                    "away_penalties": penalties.get("away"),
                    "legs": [
                        {
                            "match": leg,
                            "url": reverse("web:match-detail", kwargs={"match_id": leg.pk}),
                        }
                        for leg in legs
                    ],
                    "is_current": any(leg.pk == match.pk for leg in legs),
                }
            )

        rounds.append(
            {
                "name": round_name,
                "start": min(row.start_timestamp for row in rows),
                "pairings": pairings,
            }
        )

    rounds.sort(key=lambda item: (item["start"], item["name"]))
    return {"available": bool(rounds), "rounds": rounds}


def _live_status_with_fallback(match, provider_status, *, fixture_fetched_at=None):
    """Select verified fresh LIVE minute; never override official terminal status."""
    current = provider_status if isinstance(provider_status, dict) else {}
    if (match.status or "").strip().lower() != "live":
        return current
    if str(current.get("short") or "").upper() in FINISHED_API_STATUSES:
        return current
    raw = match.raw_data if isinstance(match.raw_data, dict) else {}
    api = raw.get("api_football") or {}
    if not isinstance(api, dict):
        return current
    fixture = api.get("fixture") or {}
    backup = (
        (fixture.get("status") if isinstance(fixture, dict) else None)
        or api.get("status") or {}
    )
    if not isinstance(backup, dict):
        return current

    newer_clock = (
        fixture_fetched_at is not None
        and match.updated_at is not None
        and match.updated_at > fixture_fetched_at
    )
    if current.get("elapsed") is not None:
        if not newer_clock:
            return current
        try:
            clock_minute = int(backup.get("elapsed"))
            fixture_minute = int(current["elapsed"])
        except (TypeError, ValueError):
            return current
        if (
            isinstance(backup.get("elapsed"), bool)
            or isinstance(current["elapsed"], bool)
            or not 0 <= clock_minute <= 150
            or not 0 <= fixture_minute <= 150
            or clock_minute < fixture_minute
        ):
            return current
        merged = dict(current)
        merged["elapsed"] = clock_minute
        short = str(backup.get("short") or "").upper()
        if short in LIVE_API_STATUSES:
            merged["short"] = short
        return merged

    merged = dict(current)
    for key in ("elapsed", "short", "long"):
        if merged.get(key) in (None, "") and backup.get(key) not in (None, ""):
            merged[key] = backup[key]
    return merged


def _display_fixture_status(match, short, elapsed):
    status = (match.status or "").strip().lower()

    canonical = {
        "finished": "FT",
        "interrupted": "INT",
        "suspended": "SUSP",
        "postponed": "PST",
        "cancelled": "CANC",
        "abandoned": "ABD",
        "awarded": "AWD",
        "walkover": "WO",
        "scheduled": "NS",
    }

    if status in canonical:
        return canonical[status], None

    return short, elapsed


def _status_text(match, short, long_status, elapsed):
    status = (match.status or "").strip().lower()

    if status in {"finished", "awarded", "walkover"}:
        return _("ЗАВЕРШЁН")

    if status == "postponed":
        return _("ПЕРЕНЕСЁН")

    if status == "cancelled":
        return _("ОТМЕНЁН")

    if status in {"interrupted", "suspended", "abandoned"}:
        return _("ПРИОСТАНОВЛЕН")

    if status == "scheduled":
        return _("ДО НАЧАЛА")

    if short in FINISHED_API_STATUSES:
        return _("ЗАВЕРШЁН")

    if status == "live" or short in LIVE_API_STATUSES:
        if short == "HT":
            return _("ПЕРЕРЫВ")

        if elapsed is not None:
            return f"LIVE · {elapsed}′"

        return "LIVE"

    return _("ДО НАЧАЛА")



def build_match_center(match):
    raws = {
        data_type: _latest_raw(
            match,
            data_type,
        )
        for data_type in (
            "fixture",
            "event",
            "statistics",
            "lineups",
            "players",
        )
    }

    fixture_rows = _response(
        raws["fixture"]
    )

    fixture_row = (
        fixture_rows[0]
        if fixture_rows
        else {}
    )

    fixture = (
        fixture_row.get("fixture")
        or {}
    )

    api_status = _live_status_with_fallback(
        match,
        fixture.get("status") or {},
        fixture_fetched_at=raws["fixture"].fetched_at if raws["fixture"] else None,
    )

    short = (
        api_status.get("short")
        or ""
    )

    long_status = (
        api_status.get("long")
        or ""
    )

    elapsed = api_status.get("elapsed")

    short, elapsed = _display_fixture_status(
        match, short, elapsed
    )

    team_ids = _team_external_ids(
        match
    )

    event_rows, events_source = _select_match_event_rows(
        match, _response(raws["event"]), team_ids
    )

    events = _build_events(
        event_rows,
        match,
        team_ids,
    )

    statistics = _build_statistics(
        _response(
            raws["statistics"]
        ),
        match,
        team_ids,
    )

    statistics_source = (
        "raw"
        if statistics
        else None
    )

    if not statistics:
        statistics = (
            _build_normalized_statistics(
                match
            )
        )

        if statistics:
            statistics_source = (
                "normalized"
            )

    promiedos_stat_time = None
    if not statistics:
        statistics, promiedos_stat_time = _promiedos_statistics_fallback(match)
        if statistics:
            statistics_source = "promiedos"

    lineup_rows = _response(
        raws["lineups"]
    )
    player_photos = _player_photo_map(
        _response(raws["players"])
    )

    # Existing product-synced API-Football rosters already carry source
    # citizenship; match lineups only carry IDs/names in most responses.
    # Use only the exact same-provider player ID on the exact canonical team.
    from web.services.team_center import _official_registered_squad
    home_nationalities = {
        str(p["id"]): p["nationality"]
        for p in _official_registered_squad(match.home_team)
        if p.get("nationality") and p.get("id") is not None
    }
    away_nationalities = {
        str(p["id"]): p["nationality"]
        for p in _official_registered_squad(match.away_team)
        if p.get("nationality") and p.get("id") is not None
    }
    home_lineup = _build_lineup(
        lineup_rows,
        "home",
        match,
        team_ids,
        event_rows,
        player_photos,
        home_nationalities,
        api_player_ids=bool(
            team_ids.get(match.home_team_id)
            and str(((_team_row(lineup_rows, "home", match, team_ids) or {})
                     .get("team") or {}).get("id"))
            == str(team_ids[match.home_team_id])
        ),
    )

    away_lineup = _build_lineup(
        lineup_rows,
        "away",
        match,
        team_ids,
        event_rows,
        player_photos,
        away_nationalities,
        api_player_ids=bool(
            team_ids.get(match.away_team_id)
            and str(((_team_row(lineup_rows, "away", match, team_ids) or {})
                     .get("team") or {}).get("id"))
            == str(team_ids[match.away_team_id])
        ),
    )

    fetched = [
        raw.fetched_at
        for raw in raws.values()
        if raw is not None
    ]
    if promiedos_stat_time is not None:
        fetched.append(promiedos_stat_time)

    status = (
        match.status
        or ""
    ).strip().lower()

    is_live = (
        status == "live"
        or short in LIVE_API_STATUSES
    )
    # CANONICAL LIVE GUARD V2
    is_live = bool(is_live) and (
        (match.status or "").strip().lower()
        not in {
            "finished",
            "interrupted",
            "suspended",
            "postponed",
            "cancelled",
            "canc",
            "abandoned",
            "awarded",
            "walkover",
            "scheduled",
        }
        and short not in FINISHED_API_STATUSES
    )

    standings = _build_standings(
        match,
        team_ids,
    )
    bracket = _build_knockout_bracket(match)

    return {
        "fixture_status_short": short,
        "fixture_status_long": long_status,
        "elapsed": elapsed,
        "is_live": is_live,
        "status_text": _status_text(
            match,
            short,
            long_status,
            elapsed,
        ),
        "venue": (
            (fixture.get("venue") or {})
            .get("name")
            or ""
        ),
        "referee": (
            fixture.get("referee")
            or ""
        ),
        "events": events,
        "events_source": events_source,
        "statistics": statistics,
        "statistics_source": (
            statistics_source
        ),
        "home_lineup": home_lineup,
        "away_lineup": away_lineup,
        "shared_pitch_players": _shared_pitch_players(
            home_lineup,
            away_lineup,
        ),
        "h2h": _build_h2h(match),
        "home_recent_form": _build_recent_team_form(match, match.home_team_id),
        "away_recent_form": _build_recent_team_form(match, match.away_team_id),
        "standings": standings,
        "bracket": bracket,
        "has_events": bool(events),
        "has_statistics": bool(
            statistics
        ),
        "has_lineups": bool(
            home_lineup
            or away_lineup
        ),
        "last_updated": (
            max(fetched)
            if fetched
            else None
        ),
    }


TERMINAL_MATCH_STATUSES = {
    "finished",
    "postponed",
    "cancelled",
    "canceled",
    "awarded",
    "abandoned",
}


def build_match_live_state(match):
    """
    Lightweight state for browser polling.

    Reads only our local database.
    No provider/API calls.
    """

    fixture_raw = _latest_raw(
        match,
        "fixture",
    )

    event_raw = _latest_raw(
        match,
        "event",
    )

    statistics_raw = _latest_raw(
        match,
        "statistics",
    )
    lineup_raw = _latest_raw(match, "lineups")

    fixture_rows = _response(
        fixture_raw
    )

    fixture_row = (
        fixture_rows[0]
        if fixture_rows
        else {}
    )

    fixture = (
        fixture_row.get("fixture")
        or {}
    )

    api_status = _live_status_with_fallback(
        match,
        fixture.get("status") or {},
        fixture_fetched_at=fixture_raw.fetched_at if fixture_raw else None,
    )

    short = (
        api_status.get("short")
        or ""
    )

    long_status = (
        api_status.get("long")
        or ""
    )

    elapsed = api_status.get(
        "elapsed"
    )

    short, elapsed = _display_fixture_status(
        match, short, elapsed
    )

    team_ids = _team_external_ids(
        match
    )

    live_event_rows, events_source = _select_match_event_rows(
        match, _response(event_raw), team_ids
    )
    events = _build_events(
        live_event_rows,
        match,
        team_ids,
    )

    # The live polling endpoint can reveal when a starting XI first
    # becomes available. The browser refreshes the complete, safe HTML
    # lineup once, instead of generating player links from raw JSON in JS.
    lineup_rows = _response(lineup_raw)
    def native_side_has_lineup(team_native_id):
        return bool(team_native_id) and any(
            isinstance(item, dict)
            and isinstance(item.get("team"), dict)
            and str(item["team"].get("id") or "") == str(team_native_id)
            and bool(item.get("startXI") or item.get("substitutes"))
            for item in lineup_rows
        )
    home_xi = native_side_has_lineup(team_ids.get(match.home_team_id))
    away_xi = native_side_has_lineup(team_ids.get(match.away_team_id))
    has_native_lineups = home_xi or away_xi

    status = (
        match.status
        or ""
    ).strip().lower()

    terminal = (
        status
        in TERMINAL_MATCH_STATUSES
        or short
        in FINISHED_API_STATUSES
    )

    is_live = (
        not terminal
        and status not in {
            "interrupted", "suspended",
            "postponed", "cancelled",
            "abandoned", "awarded", "walkover",
        }
        and (
            status == "live"
            or short in LIVE_API_STATUSES
        )
    )
    # CANONICAL LIVE GUARD V2
    is_live = bool(is_live) and (
        (match.status or "").strip().lower()
        not in {
            "finished",
            "interrupted",
            "suspended",
            "postponed",
            "cancelled",
            "canc",
            "abandoned",
            "awarded",
            "walkover",
            "scheduled",
        }
        and short not in FINISHED_API_STATUSES
    )

    statistics = _build_statistics(
        _response(statistics_raw),
        match,
        team_ids,
    )
    stats_source = "api_football" if statistics else None
    promiedos_stat_time = None
    if not statistics:
        statistics, promiedos_stat_time = _promiedos_statistics_fallback(match)
        if statistics:
            stats_source = "promiedos"

    fetched = [
        raw.fetched_at
        for raw in (
            fixture_raw,
            event_raw,
            statistics_raw,
        )
        if raw is not None
    ]
    if promiedos_stat_time is not None:
        fetched.append(promiedos_stat_time)

    return {
        "match_id": match.id,
        "status": status,
        "status_short": short,
        "elapsed": elapsed,
        "is_live": is_live,
        "terminal": terminal,
        "status_text": _status_text(
            match,
            short,
            long_status,
            elapsed,
        ),
        "home_score": (
            match.home_score
        ),
        "away_score": (
            match.away_score
        ),
        "events": [
            {
                key: value
                for key, value
                in event.items()
                if key != "_sort"
            }
            for event in events
        ],
        "event_count": len(events),
        "events_source": events_source,
        "statistics": statistics,
        "statistics_source": stats_source,
        "has_statistics": bool(statistics),
        "has_lineups": has_native_lineups,
        "has_home_lineup": home_xi,
        "has_away_lineup": away_xi,
        "last_updated": (
            max(fetched).isoformat()
            if fetched
            else None
        ),
    }

# VERIFIED MULTISOURCE DETAILS v1: additive, source-labeled DB-only fallback.
# Preserve the preexisting Match Center implementations and API precedence.
from web.services.verified_multisource_fallback import (
    add_verified_fallback as _ms_multisource_fallback,
)

def _verified_match_player_ratings(match):
    """Post-match only. Native API-Football /fixtures/players ratings, no estimates."""
    if (match.status or "").strip().lower() != "finished":
        return {"home":[],"away":[]}
    raw=_latest_raw(match, "players")
    rows=_response(raw)
    ids=_team_external_ids(match)
    result={"home":[],"away":[]}
    for team_row in rows:
        if not isinstance(team_row,dict):
            continue
        team=team_row.get("team") or {}
        source_id=str(team.get("id") or "")
        if source_id and source_id == ids.get(match.home_team_id):
            side="home"
        elif source_id and source_id == ids.get(match.away_team_id):
            side="away"
        else:
            continue  # no name-only match: identity must be verified
        for row in team_row.get("players") or []:
            if not isinstance(row,dict):
                continue
            player=row.get("player") or {}
            games=(row.get("statistics") or [{}])[0]
            if not isinstance(games,dict):
                continue
            games=games.get("games") or {}
            try:
                value=float(games.get("rating"))
            except (TypeError, ValueError):
                continue
            if not 0.0<value<=10.0:
                continue
            name=str(player.get("name") or "").strip()
            if not name:
                continue
            result[side].append({
                "id":player.get("id"),"name":name,
                "rating":round(value,1),
                "position":str(games.get("position") or ""),
            })
    for side in result:
        result[side].sort(key=lambda row:(-row["rating"],row["name"]))
        result[side]=result[side][:8]
    return result



def _add_verified_player_links(center):
    """One batched existence check; never link an untrusted fallback provider ID."""
    from web.services.native_player_sections import player_url, published_player_ids

    ids = set()
    for side in ("home", "away"):
        lineup = center.get(side + "_lineup")
        if not isinstance(lineup, dict) or not lineup.get("api_player_ids"):
            continue
        for key in ("start", "subs"):
            for player in lineup.get(key) or []:
                if isinstance(player, dict):
                    ids.add(player.get("id"))
    for side in ("home", "away"):
        for player in center.get("player_ratings", {}).get(side, []):
            if isinstance(player, dict):
                ids.add(player.get("id"))
    ids = published_player_ids(ids) if ids else set()
    if not ids:
        return center

    for side in ("home", "away"):
        lineup = center.get(side + "_lineup")
        if isinstance(lineup, dict) and lineup.get("api_player_ids"):
            for key in ("start", "subs"):
                for player in lineup.get(key) or []:
                    if str(player.get("id")) in ids:
                        player["profile_url"] = player_url(player["id"])
    for player in center.get("shared_pitch_players") or []:
        lineup = center.get(str(player.get("side")) + "_lineup")
        if isinstance(lineup, dict) and lineup.get("api_player_ids"):
            if str(player.get("id")) in ids:
                player["profile_url"] = player_url(player["id"])
    for side in ("home", "away"):
        for player in center.get("player_ratings", {}).get(side, []):
            if str(player.get("id")) in ids:
                player["profile_url"] = player_url(player["id"])
    return center

_ms_original_center = build_match_center
_ms_original_live_state = build_match_live_state


def build_match_center(match):
    center = _ms_multisource_fallback(
        match,
        _ms_original_center(match),
        _build_statistics,
        _build_lineup,
        _shared_pitch_players,
        _team_external_ids,
        live=False,
    )
    ratings = _verified_match_player_ratings(match)
    center["player_ratings"] = ratings
    center["has_player_ratings"] = bool(ratings["home"] or ratings["away"])
    from web.services.provider_product_enrichment import (
        fill_match_venue_referee, match_period_scores,
    )
    center = fill_match_venue_referee(match, center)
    center["period_scores"] = match_period_scores(match)
    return _add_verified_player_links(center)


def build_match_live_state(match):
    result = _ms_multisource_fallback(
        match,
        _ms_original_live_state(match),
        _build_statistics,
        _build_lineup,
        _shared_pitch_players,
        _team_external_ids,
        live=True,
    )
    # Source-labeled verified fallback may have filled a missing side.
    result["has_home_lineup"] = bool(
        result.get("has_home_lineup") or result.get("home_lineup")
    )
    result["has_away_lineup"] = bool(
        result.get("has_away_lineup") or result.get("away_lineup")
    )
    result["has_lineups"] = (
        result["has_home_lineup"] or result["has_away_lineup"]
    )
    return result
