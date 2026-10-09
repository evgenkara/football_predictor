import hashlib
import json
import re
import unicodedata
from datetime import datetime
from difflib import SequenceMatcher
from zoneinfo import ZoneInfo

import requests


API_BASE = "https://api.promiedos.com.ar"
API_HEADERS = {
    "X-VER": "1.11.7.5",
    "Accept": "application/json",
    "User-Agent": "magicscore-provider-data/1.0",
}

PROMIEDOS_TZ = ZoneInfo("America/Argentina/Buenos_Aires")


def normalize_name(value):
    value = str(value or "").lower()

    value = "".join(
        c
        for c in unicodedata.normalize("NFKD", value)
        if not unicodedata.combining(c)
    )

    value = re.sub(
        r"[^a-z0-9 ]+",
        " ",
        value,
    )

    weak = {
        "fc",
        "cf",
        "sc",
        "ac",
        "club",
    }

    return " ".join(
        token
        for token in value.split()
        if token not in weak
    )


def name_similarity(a, b):
    a = normalize_name(a)
    b = normalize_name(b)

    if not a or not b:
        return 0.0

    if a == b:
        return 1.0

    return SequenceMatcher(
        None,
        a,
        b,
    ).ratio()


def parse_kickoff(value):
    """
    Promiedos displays start_time as Argentina-local wall clock:
        DD-MM-YYYY HH:MM

    Convert explicitly to UTC.
    """

    if not value:
        return None

    dt = datetime.strptime(
        value,
        "%d-%m-%Y %H:%M",
    )

    return (
        dt
        .replace(tzinfo=PROMIEDOS_TZ)
        .astimezone(ZoneInfo("UTC"))
    )


def iter_games(payload):
    """
    Yield (league, game) from /games/{date}.
    """

    if not isinstance(payload, dict):
        return

    leagues = payload.get("leagues") or []

    if not isinstance(leagues, list):
        return

    for league in leagues:
        if not isinstance(league, dict):
            continue

        games = league.get("games") or []

        if not isinstance(games, list):
            continue

        for game in games:
            if not isinstance(game, dict):
                continue

            yield league, game


def team_data(game, side):
    teams = game.get("teams") or []

    if not isinstance(teams, list):
        return {}

    index = 0 if side == "home" else 1

    if len(teams) <= index:
        return {}

    value = teams[index]

    return value if isinstance(value, dict) else {}


def is_finished(game):
    status = game.get("status") or {}

    if not isinstance(status, dict):
        return False

    return status.get("enum") == 3


def json_sha256(content):
    return hashlib.sha256(content).hexdigest()


def sanitized_headers(response):
    allowed = {
        "content-type",
        "cache-control",
        "etag",
        "last-modified",
        "date",
        "age",
    }

    result = {}

    for key, value in response.headers.items():
        if key.lower() in allowed:
            result[key.lower()] = value

    return result


class PromiedosClient:
    def __init__(self, timeout=30):
        self.timeout = timeout

    def get_games(self, day):
        api_date = day.strftime("%d-%m-%Y")

        url = f"{API_BASE}/games/{api_date}"

        response = requests.get(
            url,
            headers=API_HEADERS,
            timeout=self.timeout,
        )

        response.raise_for_status()

        return response

    def decode_json(self, response):
        return json.loads(
            response.content.decode("utf-8")
        )


def get_gamecenter(match_id, timeout=30):
    url = f"{API_BASE}/gamecenter/{match_id}"

    response = requests.get(
        url,
        headers=API_HEADERS,
        timeout=timeout,
    )

    response.raise_for_status()

    return response


def _real_value(value):
    if value is None:
        return False

    if isinstance(value, str):
        value = value.strip()

        if not value:
            return False

        if value.lower() in {
            "none",
            "null",
            "nan",
            "n/a",
            "-",
        }:
            return False

    return True


def analyze_gamecenter(payload):
    """
    Return semantic capability results for one raw gamecenter payload.

    Result:
        {
            "team_match_stats": {...},
            "lineups": {...},
            "events": {...},
        }
    """

    game = (
        payload.get("game")
        if isinstance(payload, dict)
        else None
    ) or {}

    # ---------------------------------------------------------
    # TEAM STATS
    # ---------------------------------------------------------

    statistics = game.get("statistics") or []

    stats_count = 0

    if isinstance(statistics, list):
        for row in statistics:
            if not isinstance(row, dict):
                continue

            values = row.get("values") or []

            if (
                isinstance(values, list)
                and len(values) >= 2
                and _real_value(values[0])
                and _real_value(values[1])
            ):
                stats_count += 1

    if stats_count >= 8:
        stats_status = "success"
        stats_quality = 1.0

    elif stats_count >= 4:
        stats_status = "success"
        stats_quality = 0.70

    else:
        stats_status = "empty"
        stats_quality = 0.0

    # ---------------------------------------------------------
    # LINEUPS
    # ---------------------------------------------------------

    players = game.get("players") or {}

    lineups = (
        players.get("lineups")
        if isinstance(players, dict)
        else {}
    ) or {}

    lineup_teams = (
        lineups.get("teams")
        if isinstance(lineups, dict)
        else []
    ) or []

    counts = []

    if isinstance(lineup_teams, list):
        for team in lineup_teams[:2]:
            starting = (
                team.get("starting")
                if isinstance(team, dict)
                else []
            ) or []

            counts.append(
                len(starting)
                if isinstance(starting, list)
                else 0
            )

    while len(counts) < 2:
        counts.append(0)

    home_xi, away_xi = counts[:2]

    lineup_count = home_xi + away_xi

    if home_xi >= 11 and away_xi >= 11:
        lineup_status = "success"
        lineup_quality = 1.0

    elif home_xi >= 7 and away_xi >= 7:
        lineup_status = "partial"
        lineup_quality = 0.70

    else:
        lineup_status = "empty"
        lineup_quality = 0.0

    # ---------------------------------------------------------
    # EVENTS
    # ---------------------------------------------------------

    stages = game.get("events") or []

    event_count = 0

    if isinstance(stages, list):
        for stage in stages:
            if not isinstance(stage, dict):
                continue

            rows = stage.get("rows") or []

            if not isinstance(rows, list):
                continue

            for row in rows:
                if not isinstance(row, dict):
                    continue

                events = row.get("events") or []

                if isinstance(events, list):
                    event_count += len(events)

    event_status = (
        "success"
        if event_count > 0
        else "empty"
    )

    return {
        "team_match_stats": {
            "status": stats_status,
            "item_count": stats_count,
            "quality_score": stats_quality,
        },

        "lineups": {
            "status": lineup_status,
            "item_count": lineup_count,
            "quality_score": lineup_quality,
        },

        "events": {
            "status": event_status,
            "item_count": event_count,
            "quality_score": (
                1.0
                if event_count > 0
                else 0.0
            ),
        },
    }
