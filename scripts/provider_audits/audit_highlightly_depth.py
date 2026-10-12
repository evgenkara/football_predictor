from __future__ import annotations

import json
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import requests


ROOT = Path(__file__).resolve().parents[2]
BASE = "https://soccer.highlightly.net"

SLEEP = 0.30


# ------------------------------------------------------------------
# Deliberately heterogeneous admission board:
#
# 1. elite control
# 2. lower English tier
# 3. South America
# 4. Brazil
# 5. Korea
# 6. Japan
# 7. China
# 8. Ukraine
# ------------------------------------------------------------------

LEAGUES = [
    {
        "country": "England",
        "league": "Premier League",
        "id": 33973,
    },
    {
        "country": "England",
        "league": "National League",
        "id": 37377,
    },
    {
        "country": "Argentina",
        "league": "Primera Nacional",
        "id": 110563,
    },
    {
        "country": "Brazil",
        "league": "Serie B",
        "id": 62056,
    },
    {
        "country": "South Korea",
        "league": "K League 1",
        "id": 249276,
    },
    {
        "country": "Japan",
        "league": "J2 League",
        "id": 85033,
    },
    {
        "country": "China",
        "league": "League One",
        "id": 145454,
    },
    {
        "country": "Ukraine",
        "league": "Persha Liga",
        "id": 285018,
    },
]

SEASONS = [
    2020,
    2026,
]


def read_env():
    values = {}

    for raw in (
        ROOT / ".env"
    ).read_text(
        encoding="utf-8",
        errors="ignore",
    ).splitlines():

        line = raw.strip()

        if (
            not line
            or line.startswith("#")
            or "=" not in line
        ):
            continue

        key, value = line.split(
            "=",
            1,
        )

        values[key.strip()] = (
            value.strip()
        )

    return values


env = read_env()

api_key = env.get(
    "HIGHLIGHTLY_API_KEY"
)

if not api_key:
    raise SystemExit(
        "HIGHLIGHTLY_API_KEY missing"
    )


session = requests.Session()

headers = {
    "x-rapidapi-key":
        api_key,
}


requests_used = 0
http_counter = Counter()


def request(path, *, params=None):
    global requests_used

    r = session.get(
        BASE + path,
        params=params,
        headers=headers,
        timeout=30,
    )

    requests_used += 1
    http_counter[
        r.status_code
    ] += 1

    try:
        payload = r.json()
    except Exception:
        payload = None

    return r, payload


def nonempty(value):
    if value is None:
        return False

    if isinstance(
        value,
        (list, dict, str),
    ):
        return len(value) > 0

    return True


def list_len(value):
    return (
        len(value)
        if isinstance(value, list)
        else 0
    )


def state_description(match):
    state = match.get(
        "state"
    ) or {}

    return str(
        state.get(
            "description"
        )
        or ""
    )


def is_finished(match):
    return (
        "finished"
        in state_description(
            match
        ).casefold()
    )


def match_time(match):
    for key in [
        "date",
        "kickoff",
        "kickoffTime",
        "startDate",
        "startTime",
    ]:
        value = match.get(key)

        if value:
            return value

    return None


def team_name(match, side):
    team = match.get(
        f"{side}Team"
    ) or {}

    return (
        team.get("name")
        or "?"
    )


def endpoint_summary(
    payload,
    status,
):
    result = {
        "http": status,
        "available": (
            status == 200
            and nonempty(payload)
        ),
        "type": type(
            payload
        ).__name__,
    }

    if isinstance(
        payload,
        dict,
    ):
        result["keys"] = sorted(
            payload.keys()
        )

    elif isinstance(
        payload,
        list,
    ):
        result["rows"] = len(
            payload
        )

        if (
            payload
            and isinstance(
                payload[0],
                dict,
            )
        ):
            result[
                "first_keys"
            ] = sorted(
                payload[0].keys()
            )

    return result


def analyse_detail(payload):
    if not isinstance(
        payload,
        dict,
    ):
        return {}

    result = {}

    for key in [
        "events",
        "statistics",
        "venue",
        "referee",
        "weather",
        "news",
        "predictions",
        "momentum",
        "injuries",
    ]:
        value = payload.get(key)

        result[key] = {
            "present":
                key in payload,

            "nonempty":
                nonempty(value),

            "count":
                list_len(value),
        }

    return result


def analyse_stats(payload):
    result = {
        "teams": 0,
        "stat_names": [],
    }

    if not isinstance(
        payload,
        list,
    ):
        return result

    names = set()

    for side in payload:
        if not isinstance(
            side,
            dict,
        ):
            continue

        result["teams"] += 1

        for stat in (
            side.get(
                "statistics"
            )
            or []
        ):
            if not isinstance(
                stat,
                dict,
            ):
                continue

            name = (
                stat.get(
                    "displayName"
                )
                or stat.get("name")
            )

            if name:
                names.add(
                    str(name)
                )

    result["stat_names"] = sorted(
        names
    )

    result["stat_count"] = len(
        names
    )

    return result


def analyse_lineups(payload):
    result = {
        "teams": 0,
        "formations": [],
        "player_objects": 0,
    }

    if not isinstance(
        payload,
        dict,
    ):
        return result

    formations = []

    player_count = 0

    for side_name in [
        "home",
        "away",
    ]:
        side = payload.get(
            side_name
        )

        if not isinstance(
            side,
            dict,
        ):
            continue

        result["teams"] += 1

        formation = side.get(
            "formation"
        )

        if formation:
            formations.append(
                formation
            )

        # Count recursively only likely player collections.
        for key in [
            "initialLineup",
            "lineup",
            "bench",
            "substitutes",
        ]:
            value = side.get(key)

            if not isinstance(
                value,
                list,
            ):
                continue

            for row in value:
                if isinstance(
                    row,
                    list,
                ):
                    player_count += len(
                        row
                    )
                else:
                    player_count += 1

    result[
        "formations"
    ] = formations

    result[
        "player_objects"
    ] = player_count

    return result


def analyse_box(payload):
    result = {
        "teams": 0,
        "players": 0,
        "stat_names": [],
    }

    if not isinstance(
        payload,
        list,
    ):
        return result

    stat_names = set()

    for team in payload:
        if not isinstance(
            team,
            dict,
        ):
            continue

        result["teams"] += 1

        rows = (
            team.get("boxScores")
            or team.get("boxScore")
            or team.get("players")
            or []
        )

        if not isinstance(
            rows,
            list,
        ):
            continue

        result[
            "players"
        ] += len(rows)

        for row in rows:
            if not isinstance(
                row,
                dict,
            ):
                continue

            stats = (
                row.get(
                    "statistics"
                )
                or []
            )

            if isinstance(
                stats,
                dict,
            ):
                stat_names.update(
                    stats.keys()
                )

            elif isinstance(
                stats,
                list,
            ):
                for stat in stats:
                    if not isinstance(
                        stat,
                        dict,
                    ):
                        continue

                    name = (
                        stat.get(
                            "displayName"
                        )
                        or stat.get(
                            "name"
                        )
                    )

                    if name:
                        stat_names.add(
                            str(name)
                        )

    result[
        "stat_names"
    ] = sorted(
        stat_names
    )

    result[
        "stat_count"
    ] = len(
        stat_names
    )

    return result


print("=" * 120)
print("HIGHLIGHTLY P1/P2 — MATCH DEPTH ADMISSION")
print("=" * 120)

print(
    "targets:",
    len(LEAGUES),
    "leagues ×",
    len(SEASONS),
    "seasons",
)

print()


results = []


for league in LEAGUES:

    for season in SEASONS:

        print(
            f"{league['country']} | "
            f"{league['league']} | "
            f"{season}"
        )

        # ----------------------------------------------------------
        # 1 request to discover a match in this league/season.
        # ----------------------------------------------------------

        r, payload = request(
            "/matches",
            params={
                "leagueId":
                    league["id"],

                "season":
                    season,

                "limit":
                    100,

                "offset":
                    0,
            },
        )

        row = {
            **league,
            "season": season,
            "matches_http":
                r.status_code,
            "matches_plan":
                (
                    payload.get("plan")
                    if isinstance(
                        payload,
                        dict,
                    )
                    else None
                ),
            "matches_total":
                (
                    (
                        payload.get(
                            "pagination"
                        )
                        or {}
                    ).get(
                        "totalCount"
                    )
                    if isinstance(
                        payload,
                        dict,
                    )
                    else None
                ),
        }

        matches = (
            payload.get("data")
            if (
                r.status_code == 200
                and isinstance(
                    payload,
                    dict,
                )
            )
            else []
        ) or []

        finished = [
            x
            for x in matches
            if (
                isinstance(x, dict)
                and is_finished(x)
            )
        ]

        selected = (
            finished[-1]
            if finished
            else (
                matches[-1]
                if matches
                else None
            )
        )

        if not selected:
            row["status"] = (
                "NO_MATCH"
            )

            results.append(row)

            print(
                "  NO MATCH "
                f"http={r.status_code} "
                f"total={row['matches_total']}"
            )

            print()
            continue

        match_id = selected.get(
            "id"
        )

        row.update({
            "match_id":
                match_id,

            "state":
                state_description(
                    selected
                ),

            "kickoff":
                match_time(
                    selected
                ),

            "home":
                team_name(
                    selected,
                    "home",
                ),

            "away":
                team_name(
                    selected,
                    "away",
                ),
        })

        print(
            f"  match={match_id} "
            f"{row['home']} — "
            f"{row['away']} "
            f"state={row['state']} "
            f"total={row['matches_total']}"
        )

        # ----------------------------------------------------------
        # Exactly 4 depth calls.
        #
        # Detail itself should contain events and may carry
        # venue/referee/weather/news/etc.
        # ----------------------------------------------------------

        endpoints = {
            "detail":
                f"/matches/{match_id}",

            "statistics":
                f"/statistics/{match_id}",

            "lineups":
                f"/lineups/{match_id}",

            "box_score":
                f"/box-score/{match_id}",
        }

        endpoint_payloads = {}

        for name, path in (
            endpoints.items()
        ):
            er, ep = request(
                path
            )

            endpoint_payloads[
                name
            ] = ep

            row[name] = (
                endpoint_summary(
                    ep,
                    er.status_code,
                )
            )

            print(
                f"    {name:<11} "
                f"HTTP={er.status_code:<3} "
                f"available="
                f"{row[name]['available']}"
            )

            time.sleep(SLEEP)

        row[
            "detail_features"
        ] = analyse_detail(
            endpoint_payloads[
                "detail"
            ]
        )

        row[
            "statistics_features"
        ] = analyse_stats(
            endpoint_payloads[
                "statistics"
            ]
        )

        row[
            "lineup_features"
        ] = analyse_lineups(
            endpoint_payloads[
                "lineups"
            ]
        )

        row[
            "box_features"
        ] = analyse_box(
            endpoint_payloads[
                "box_score"
            ]
        )

        row["status"] = "OK"

        results.append(row)

        print(
            "    team-stat fields:",
            row[
                "statistics_features"
            ].get(
                "stat_count",
                0,
            ),
        )

        print(
            "    lineup players:",
            row[
                "lineup_features"
            ].get(
                "player_objects",
                0,
            ),
        )

        print(
            "    box players:",
            row[
                "box_features"
            ].get(
                "players",
                0,
            ),
        )

        print(
            "    detail:",
            {
                key:
                    value["nonempty"]
                for key, value
                in row[
                    "detail_features"
                ].items()
            },
        )

        print()


# ------------------------------------------------------------------
# Summary matrix
# ------------------------------------------------------------------

print()
print("=" * 120)
print("P1/P2 MATRIX")
print("=" * 120)

print(
    f"{'COUNTRY':<14}"
    f"{'LEAGUE':<24}"
    f"{'YR':>5} "
    f"{'MATCHES':>7} "
    f"{'DETAIL':>7} "
    f"{'STATS':>7} "
    f"{'LINEUP':>7} "
    f"{'BOX':>7}"
)


for row in results:

    def yes(key):
        value = row.get(key)

        return (
            "YES"
            if (
                isinstance(
                    value,
                    dict,
                )
                and value.get(
                    "available"
                )
            )
            else "NO"
        )

    print(
        f"{row['country']:<14}"
        f"{row['league'][:23]:<24}"
        f"{row['season']:>5} "
        f"{str(row.get('matches_total')):>7} "
        f"{yes('detail'):>7} "
        f"{yes('statistics'):>7} "
        f"{yes('lineups'):>7} "
        f"{yes('box_score'):>7}"
    )


print()
print("=" * 120)
print("COVERAGE BY ENDPOINT")
print("=" * 120)


valid = [
    row
    for row in results
    if row.get("match_id")
]

den = len(valid)

for key in [
    "detail",
    "statistics",
    "lineups",
    "box_score",
]:
    num = sum(
        bool(
            isinstance(
                row.get(key),
                dict,
            )
            and row[key].get(
                "available"
            )
        )
        for row in valid
    )

    print(
        f"{key:<15}"
        f"{num}/{den} "
        f"= "
        f"{num / den:.2%}"
        if den
        else f"{key}: N/A"
    )


print()
print("=" * 120)
print("CURRENT vs HISTORICAL")
print("=" * 120)

for season in SEASONS:

    group = [
        row
        for row in valid
        if row["season"] == season
    ]

    print()
    print("SEASON", season)

    for key in [
        "statistics",
        "lineups",
        "box_score",
    ]:
        num = sum(
            bool(
                isinstance(
                    row.get(key),
                    dict,
                )
                and row[key].get(
                    "available"
                )
            )
            for row in group
        )

        print(
            f"  {key:<12}"
            f"{num}/{len(group)}"
        )


print()
print("=" * 120)
print("REQUEST AUDIT")
print("=" * 120)

print(
    "requests used:",
    requests_used,
)

print(
    "HTTP status counts:",
    dict(http_counter),
)


stamp = datetime.now(
    timezone.utc
).strftime(
    "%Y%m%dT%H%M%SZ"
)

outdir = (
    ROOT
    / "artifacts"
    / "provider_audits"
    / f"highlightly_depth_{stamp}"
)

outdir.mkdir(
    parents=True,
    exist_ok=True,
)

(outdir / "report.json").write_text(
    json.dumps(
        {
            "schema":
                "highlightly_depth_p1_p2_v1",

            "created_at":
                datetime.now(
                    timezone.utc
                ).isoformat(),

            "requests_used":
                requests_used,

            "http_status":
                dict(
                    http_counter
                ),

            "results":
                results,
        },
        ensure_ascii=False,
        indent=2,
    ),
    encoding="utf-8",
)

print(
    "artifact:",
    outdir,
)
