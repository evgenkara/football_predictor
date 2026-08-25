import hashlib
import json
import os
import time
from pathlib import Path

import requests

from dotenv import load_dotenv


load_dotenv(".env")



API_KEY = os.getenv(
    "API_FOOTBALL_API_KEY"
)

if not API_KEY:
    raise RuntimeError(
        "API_FOOTBALL_API_KEY "
        "not found in .env"
    )


BASE_URL = (
    "https://v3.football.api-sports.io"
)

HEADERS = {
    "x-apisports-key": API_KEY,
}


SEASON = 2024

SAMPLE_SIZE = 10


LEAGUES = {
    "Premier League": 39,
    "LaLiga": 140,
    "Serie A": 135,
    "Bundesliga": 78,
    "Ligue 1": 61,
}


CACHE_DIR = Path(
    "cache/api_football"
)

CACHE_DIR.mkdir(
    parents=True,
    exist_ok=True,
)


NETWORK_REQUESTS = 0
CACHE_HITS = 0

# Free API-Football:
# 10 requests / minute.
#
# 6.5 seconds gives us a safe margin:
# ~9.2 requests / minute.
REQUEST_INTERVAL = 6.5

MAX_429_RETRIES = 3

_last_network_request = 0.0
# =========================================================
# CACHE
# =========================================================

def cache_path(
    endpoint,
    params,
):

    key = json.dumps(
        {
            "endpoint": endpoint,
            "params": params,
        },
        sort_keys=True,
    )

    digest = hashlib.sha256(
        key.encode()
    ).hexdigest()

    return (
        CACHE_DIR
        / f"{digest}.json"
    )


# =========================================================
# API
# =========================================================

def api_get(
    endpoint,
    params,
):

    global NETWORK_REQUESTS
    global CACHE_HITS
    global _last_network_request

    path = cache_path(
        endpoint,
        params,
    )

    # =====================================================
    # CACHE
    # =====================================================

    if path.exists():

        CACHE_HITS += 1

        with open(
            path,
            "r",
            encoding="utf-8",
        ) as file:

            return json.load(
                file
            )

    # =====================================================
    # NETWORK
    # =====================================================

    url = (
        f"{BASE_URL}/{endpoint}"
    )

    for attempt in range(
        MAX_429_RETRIES + 1
    ):

        # ---------------------------------------------
        # Respect per-minute rate limit
        # ---------------------------------------------

        elapsed = (
            time.monotonic()
            - _last_network_request
        )

        if elapsed < REQUEST_INTERVAL:

            wait = (
                REQUEST_INTERVAL
                - elapsed
            )

            print(
                f"  rate-limit wait: "
                f"{wait:.2f}s"
            )

            time.sleep(
                wait
            )

        response = requests.get(
            url,
            headers=HEADERS,
            params=params,
            timeout=60,
        )

        _last_network_request = (
            time.monotonic()
        )

        NETWORK_REQUESTS += 1

        daily_limit = (
            response.headers.get(
                "x-ratelimit-requests-limit"
            )
        )

        daily_remaining = (
            response.headers.get(
                "x-ratelimit-requests-remaining"
            )
        )

        minute_limit = (
            response.headers.get(
                "X-RateLimit-Limit"
            )
        )

        minute_remaining = (
            response.headers.get(
                "X-RateLimit-Remaining"
            )
        )

        print(
            f"API REQUEST "
            f"#{NETWORK_REQUESTS}: "
            f"/{endpoint} "
            f"| daily="
            f"{daily_remaining}/"
            f"{daily_limit} "
            f"| minute="
            f"{minute_remaining}/"
            f"{minute_limit}"
        )

        # =================================================
        # 429
        # =================================================

        if response.status_code == 429:

            if attempt >= MAX_429_RETRIES:

                raise RuntimeError(
                    "API-Football rate limit "
                    "still active after retries: "
                    f"{response.text[:1000]}"
                )

            # Full minute window + safety margin.
            wait = 65

            print(
                f"  HTTP 429 — waiting "
                f"{wait}s before retry "
                f"({attempt + 1}/"
                f"{MAX_429_RETRIES})"
            )

            time.sleep(
                wait
            )

            continue

        # =================================================
        # OTHER HTTP ERRORS
        # =================================================

        if response.status_code != 200:

            raise RuntimeError(
                f"HTTP "
                f"{response.status_code}: "
                f"{response.text[:1000]}"
            )

        data = response.json()

        errors = (
            data.get(
                "errors"
            )
        )

        if errors:

            raise RuntimeError(
                f"API error: "
                f"{errors}"
            )

        # =================================================
        # CACHE SUCCESSFUL RESPONSE ONLY
        # =================================================

        with open(
            path,
            "w",
            encoding="utf-8",
        ) as file:

            json.dump(
                data,
                file,
                ensure_ascii=False,
                indent=2,
            )

        return data

    raise RuntimeError(
        "Unexpected API loop exit"
    )


# =========================================================
# SAMPLING
# =========================================================

def evenly_spaced_sample(
    rows,
    sample_size,
):

    if len(rows) <= sample_size:
        return rows

    if sample_size == 1:
        return [
            rows[
                len(rows) // 2
            ]
        ]

    indexes = []

    for i in range(
        sample_size
    ):

        index = round(
            i
            * (
                len(rows) - 1
            )
            / (
                sample_size - 1
            )
        )

        indexes.append(
            index
        )

    return [
        rows[index]
        for index in indexes
    ]


# =========================================================
# STAT NORMALIZATION
# =========================================================

def normalize_type(
    value,
):

    return (
        str(value)
        .strip()
        .lower()
        .replace(
            " ",
            "_",
        )
        .replace(
            "%",
            "percent",
        )
    )


def team_statistics(
    block,
):

    result = {}

    for stat in block.get(
        "statistics",
        [],
    ):

        key = normalize_type(
            stat.get(
                "type"
            )
        )

        result[key] = (
            stat.get(
                "value"
            )
        )

    return result


FIELDS = {
    "xG":
        "expected_goals",

    "Shots":
        "total_shots",

    "ShotsOnGoal":
        "shots_on_goal",

    "InsideBox":
        "shots_insidebox",

    "Possession":
        "ball_possession",

    "Corners":
        "corner_kicks",

    "Passes":
        "total_passes",

    "PassesAccurate":
        "passes_accurate",

    "Fouls":
        "fouls",

    "YellowCards":
        "yellow_cards",
}


# =========================================================
# AUDIT
# =========================================================

results = {}


print()
print(
    "=" * 120
)

print(
    "API-FOOTBALL — "
    "STATISTICS COVERAGE AUDIT"
)

print(
    "=" * 120
)

print(
    "Season:",
    SEASON,
)

print(
    "Matches per league:",
    SAMPLE_SIZE,
)


for (
    league_name,
    league_id,
) in LEAGUES.items():

    print()
    print(
        "#" * 120
    )

    print(
        league_name
    )

    print(
        "#" * 120
    )

    fixtures_data = api_get(
        "fixtures",
        {
            "league":
                league_id,

            "season":
                SEASON,

            "status":
                "FT",
        },
    )

    fixtures = (
        fixtures_data.get(
            "response",
            []
        )
    )

    fixtures = sorted(
        fixtures,
        key=lambda row:
            row[
                "fixture"
            ].get(
                "timestamp",
                0,
            ),
    )

    sample = (
        evenly_spaced_sample(
            fixtures,
            SAMPLE_SIZE,
        )
    )

    print(
        "Finished fixtures:",
        len(fixtures),
    )

    print(
        "Sample:",
        len(sample),
    )

    field_complete = {
        field: 0
        for field
        in FIELDS
    }

    matches_with_stats = 0

    match_rows = []

    for number, row in enumerate(
        sample,
        start=1,
    ):

        fixture = (
            row["fixture"]
        )

        teams = (
            row["teams"]
        )

        fixture_id = (
            fixture["id"]
        )

        home_name = (
            teams[
                "home"
            ]["name"]
        )

        away_name = (
            teams[
                "away"
            ]["name"]
        )

        print()
        print(
            f"[{number:02d}/"
            f"{len(sample):02d}] "
            f"{fixture_id} | "
            f"{home_name} - "
            f"{away_name}"
        )

        stats_data = api_get(
            "fixtures/statistics",
            {
                "fixture":
                    fixture_id,
            },
        )

        blocks = (
            stats_data.get(
                "response",
                [],
            )
        )

        if len(blocks) < 2:

            print(
                "  NO COMPLETE "
                "STATISTICS"
            )

            match_rows.append({
                "fixture":
                    fixture_id,

                "stats":
                    False,
            })

            continue

        matches_with_stats += 1

        home_stats = (
            team_statistics(
                blocks[0]
            )
        )

        away_stats = (
            team_statistics(
                blocks[1]
            )
        )

        current = {
            "fixture":
                fixture_id,

            "stats":
                True,
        }

        for (
            display_name,
            api_name,
        ) in FIELDS.items():

            home_value = (
                home_stats.get(
                    api_name
                )
            )

            away_value = (
                away_stats.get(
                    api_name
                )
            )

            complete = (
                home_value
                is not None
                and
                away_value
                is not None
            )

            if complete:

                field_complete[
                    display_name
                ] += 1

            current[
                display_name
            ] = complete

        match_rows.append(
            current
        )

        xg_home = (
            home_stats.get(
                "expected_goals"
            )
        )

        xg_away = (
            away_stats.get(
                "expected_goals"
            )
        )

        print(
            "  xG:",
            xg_home,
            "-",
            xg_away,
        )

        print(
            "  shots:",
            home_stats.get(
                "total_shots"
            ),
            "-",
            away_stats.get(
                "total_shots"
            ),
        )

    results[
        league_name
    ] = {
        "fixtures":
            len(fixtures),

        "sample":
            len(sample),

        "matches_with_stats":
            matches_with_stats,

        "fields":
            field_complete,

        "rows":
            match_rows,
    }


# =========================================================
# SUMMARY
# =========================================================

print()
print()
print(
    "=" * 140
)

print(
    "COVERAGE SUMMARY"
)

print(
    "=" * 140
)


header = (
    f"{'LEAGUE':<20}"
    f"{'N':>6}"
    f"{'STATS':>9}"
)

for field in FIELDS:

    header += (
        f"{field:>14}"
    )

print(
    header
)

print(
    "-" * 140
)


for (
    league_name,
    result,
) in results.items():

    n = result[
        "sample"
    ]

    stats_count = result[
        "matches_with_stats"
    ]

    line = (
        f"{league_name:<20}"
        f"{n:>6}"
    )

    stats_pct = (
        100
        * stats_count
        / n
        if n
        else 0
    )

    line += (
        f"{stats_pct:>8.1f}%"
    )

    for field in FIELDS:

        count = (
            result[
                "fields"
            ][field]
        )

        pct = (
            100
            * count
            / n
            if n
            else 0
        )

        line += (
            f"{pct:>13.1f}%"
        )

    print(
        line
    )


# =========================================================
# OVERALL
# =========================================================

total_matches = sum(
    value["sample"]
    for value
    in results.values()
)

total_stats = sum(
    value[
        "matches_with_stats"
    ]
    for value
    in results.values()
)


print()
print(
    "=" * 140
)

print(
    "OVERALL"
)

print(
    "=" * 140
)

print(
    "Sample matches:",
    total_matches,
)

print(
    "Matches with statistics:",
    total_stats,
)

if total_matches:

    print(
        "Statistics coverage:",
        f"{(
            100
            * total_stats
            / total_matches
        ):.1f}%",
    )


for field in FIELDS:

    complete = sum(
        value[
            "fields"
        ][field]
        for value
        in results.values()
    )

    percentage = (
        100
        * complete
        / total_matches
        if total_matches
        else 0
    )

    print(
        f"{field:20s}",
        f"{complete:3d}/"
        f"{total_matches:3d}",
        f"{percentage:6.1f}%",
    )


print()
print(
    "NETWORK REQUESTS:",
    NETWORK_REQUESTS,
)

print(
    "CACHE HITS:",
    CACHE_HITS,
)

print(
    "CACHE:",
    CACHE_DIR,
)

print()
print(
    "=" * 140
)

print(
    "DONE"
)

print(
    "=" * 140
)
