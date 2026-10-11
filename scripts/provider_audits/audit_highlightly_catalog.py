from __future__ import annotations

import csv
import json
import statistics
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import requests


ROOT = Path(__file__).resolve().parents[2]
ENV_PATH = ROOT / ".env"

DIRECT_BASE = "https://soccer.highlightly.net"
RAPID_BASE = "https://football-highlights-api.p.rapidapi.com"

PAGE_SIZE = 100
MAX_PAGES = 20
SLEEP = 0.35


def load_env(path: Path) -> dict[str, str]:
    result = {}

    for raw in path.read_text(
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

        key, value = line.split("=", 1)

        result[key.strip()] = value.strip()

    return result


env = load_env(ENV_PATH)

highlightly_key = env.get(
    "HIGHLIGHTLY_API_KEY"
)

rapid_key = env.get(
    "RAPIDAPI_KEY"
)


# ------------------------------------------------------------
# Prefer direct Highlightly.
# Fall back to RapidAPI if needed.
# ------------------------------------------------------------

candidates = []

if highlightly_key:
    candidates.append({
        "mode": "highlightly-direct",
        "base": DIRECT_BASE,
        "headers": {
            "x-rapidapi-key":
                highlightly_key,
        },
    })

if rapid_key:
    candidates.append({
        "mode": "rapidapi",
        "base": RAPID_BASE,
        "headers": {
            "x-rapidapi-key":
                rapid_key,

            "x-rapidapi-host":
                "football-highlights-api.p.rapidapi.com",
        },
    })


if not candidates:
    raise SystemExit(
        "Neither HIGHLIGHTLY_API_KEY nor RAPIDAPI_KEY is set."
    )


session = requests.Session()

selected = None
first_response = None


for candidate in candidates:

    r = session.get(
        candidate["base"] + "/leagues",
        params={
            "limit": PAGE_SIZE,
            "offset": 0,
        },
        headers=candidate["headers"],
        timeout=30,
    )

    print(
        "AUTH PROBE",
        candidate["mode"],
        "HTTP",
        r.status_code,
    )

    if r.status_code == 200:
        selected = candidate
        first_response = r
        break

    print(
        "  response:",
        r.text[:300].replace(
            "\n",
            " ",
        )
    )


if selected is None:
    raise SystemExit(
        "No working Highlightly credential/base URL."
    )


print()
print("=" * 120)
print("HIGHLIGHTLY P0 — LEAGUE CATALOG + SEASON DEPTH")
print("=" * 120)

print("mode:", selected["mode"])
print("base:", selected["base"])


def rate_headers(response):
    return {
        "limit":
            response.headers.get(
                "x-ratelimit-requests-limit"
            ),

        "remaining":
            response.headers.get(
                "x-ratelimit-requests-remaining"
            ),
    }


first_payload = first_response.json()

pagination = (
    first_payload.get("pagination")
    or {}
)

plan = (
    first_payload.get("plan")
    or {}
)

total_count = pagination.get(
    "totalCount"
)

print()
print("PLAN")
print("-" * 120)

print(
    "tier:",
    plan.get("tier"),
)

print(
    "message:",
    plan.get("message"),
)

print(
    "reported totalCount:",
    total_count,
)

print(
    "rate headers:",
    rate_headers(
        first_response
    ),
)


pages = [
    {
        "offset": 0,
        "payload": first_payload,
    }
]

leagues = list(
    first_payload.get("data")
    or []
)


offset = PAGE_SIZE


while (
    total_count is not None
    and offset < total_count
):

    if len(pages) >= MAX_PAGES:
        raise RuntimeError(
            f"MAX_PAGES={MAX_PAGES} reached "
            f"before totalCount={total_count}"
        )

    r = session.get(
        selected["base"] + "/leagues",
        params={
            "limit": PAGE_SIZE,
            "offset": offset,
        },
        headers=selected["headers"],
        timeout=30,
    )

    if r.status_code != 200:
        raise RuntimeError(
            f"HTTP {r.status_code} "
            f"at offset={offset}: "
            f"{r.text[:500]}"
        )

    payload = r.json()

    rows = (
        payload.get("data")
        or []
    )

    print(
        f"page offset={offset:<5} "
        f"rows={len(rows):<4} "
        f"remaining="
        f"{r.headers.get('x-ratelimit-requests-remaining')}"
    )

    pages.append({
        "offset": offset,
        "payload": payload,
    })

    leagues.extend(
        rows
    )

    if not rows:
        break

    offset += PAGE_SIZE

    time.sleep(SLEEP)


# ------------------------------------------------------------
# De-duplicate defensively by provider league ID.
# ------------------------------------------------------------

by_id = {}

for league in leagues:
    lid = league.get("id")

    if lid is None:
        continue

    by_id[str(lid)] = league


leagues = list(
    by_id.values()
)


def seasons_of(league):
    result = []

    for row in (
        league.get("seasons")
        or []
    ):
        value = (
            row.get("season")
            if isinstance(row, dict)
            else row
        )

        try:
            result.append(
                int(value)
            )
        except (
            TypeError,
            ValueError,
        ):
            pass

    return sorted(
        set(result)
    )


country_counts = Counter()

season_counts = []

earliest_global = None
latest_global = None

no_seasons = []

normalized = []


for league in leagues:

    country = (
        league.get("country")
        or {}
    )

    country_name = (
        country.get("name")
        or "UNKNOWN"
    )

    country_code = (
        country.get("code")
        or ""
    )

    seasons = seasons_of(
        league
    )

    country_counts[
        country_name
    ] += 1

    if seasons:
        season_counts.append(
            len(seasons)
        )

        earliest_global = (
            min(seasons)
            if earliest_global is None
            else min(
                earliest_global,
                min(seasons),
            )
        )

        latest_global = (
            max(seasons)
            if latest_global is None
            else max(
                latest_global,
                max(seasons),
            )
        )

    else:
        no_seasons.append(
            league
        )

    normalized.append({
        "id":
            league.get("id"),

        "name":
            league.get("name"),

        "country_code":
            country_code,

        "country_name":
            country_name,

        "season_count":
            len(seasons),

        "first_season": (
            min(seasons)
            if seasons
            else None
        ),

        "last_season": (
            max(seasons)
            if seasons
            else None
        ),

        "seasons":
            seasons,
    })


normalized.sort(
    key=lambda x: (
        x["country_name"],
        x["name"] or "",
        x["id"] or 0,
    )
)


now = datetime.now(
    timezone.utc
)

stamp = now.strftime(
    "%Y%m%dT%H%M%SZ"
)

outdir = (
    ROOT
    / "artifacts"
    / "provider_audits"
    / f"highlightly_p0_{stamp}"
)

outdir.mkdir(
    parents=True,
    exist_ok=True,
)


(outdir / "raw_pages.json").write_text(
    json.dumps(
        pages,
        ensure_ascii=False,
        indent=2,
    ),
    encoding="utf-8",
)


(outdir / "league_catalog.json").write_text(
    json.dumps(
        normalized,
        ensure_ascii=False,
        indent=2,
    ),
    encoding="utf-8",
)


with (
    outdir / "league_catalog.csv"
).open(
    "w",
    newline="",
    encoding="utf-8",
) as fh:

    writer = csv.DictWriter(
        fh,
        fieldnames=[
            "id",
            "name",
            "country_code",
            "country_name",
            "season_count",
            "first_season",
            "last_season",
            "seasons",
        ],
    )

    writer.writeheader()

    for row in normalized:

        out = dict(row)

        out["seasons"] = ",".join(
            str(x)
            for x in row[
                "seasons"
            ]
        )

        writer.writerow(
            out
        )


print()
print("=" * 120)
print("GLOBAL CATALOG")
print("=" * 120)

print(
    "reported totalCount:",
    total_count,
)

print(
    "unique leagues fetched:",
    len(leagues),
)

print(
    "countries:",
    len(country_counts),
)

print(
    "leagues with seasons:",
    len(leagues)
    - len(no_seasons),
)

print(
    "leagues without seasons:",
    len(no_seasons),
)

print(
    "earliest season anywhere:",
    earliest_global,
)

print(
    "latest season anywhere:",
    latest_global,
)

if season_counts:
    print(
        "seasons per league:",
        "min=",
        min(season_counts),
        "median=",
        round(
            statistics.median(
                season_counts
            ),
            1,
        ),
        "mean=",
        round(
            statistics.mean(
                season_counts
            ),
            2,
        ),
        "max=",
        max(season_counts),
    )


for year in [
    2026,
    2025,
    2024,
    2023,
    2022,
    2021,
    2020,
]:

    n = sum(
        year in row["seasons"]
        for row in normalized
    )

    print(
        f"leagues carrying season {year}:",
        n,
    )


print()
print("=" * 120)
print("TOP COUNTRIES BY LEAGUE COUNT")
print("=" * 120)

for country, count in (
    country_counts
    .most_common(40)
):
    print(
        f"{count:>4}  {country}"
    )


TARGET_TERMS = [
    "korea",
    "japan",
    "china",
    "saudi",
    "argentina",
    "brazil",
    "uruguay",
    "ukraine",
    "england",
    "spain",
    "italy",
    "germany",
    "france",
    "netherlands",
    "portugal",
    "belgium",
    "turkey",
    "united states",
    "usa",
    "mexico",
]


print()
print("=" * 120)
print("TARGET COUNTRIES / LEAGUES")
print("=" * 120)


for term in TARGET_TERMS:

    rows = [
        row
        for row in normalized
        if term in (
            row["country_name"]
            or ""
        ).casefold()
    ]

    if not rows:
        continue

    print()
    print(
        f"### {term.upper()} "
        f"({len(rows)} leagues)"
    )

    for row in rows:

        if row["seasons"]:
            span = (
                f"{row['first_season']}"
                f"–{row['last_season']} "
                f"({row['season_count']} seasons)"
            )
        else:
            span = "NO SEASONS"

        current = (
            " CURRENT_2026"
            if 2026 in row["seasons"]
            else ""
        )

        print(
            f"{row['id']:>8} | "
            f"{row['name']:<45} | "
            f"{span}"
            f"{current}"
        )


print()
print("=" * 120)
print("DEEPEST HISTORICAL LEAGUES")
print("=" * 120)

deepest = sorted(
    [
        row
        for row in normalized
        if row["seasons"]
    ],
    key=lambda x: (
        x["first_season"],
        -x["season_count"],
        x["country_name"],
        x["name"],
    ),
)

for row in deepest[:50]:
    print(
        f"{row['first_season']}–"
        f"{row['last_season']} "
        f"{row['season_count']:>3} seasons | "
        f"{row['country_name']:<24} | "
        f"{row['name']}"
    )


print()
print("=" * 120)
print("CURRENT 2026 — TARGET ASIA")
print("=" * 120)

for country_term in [
    "korea",
    "japan",
    "china",
    "saudi",
]:
    rows = [
        row
        for row in normalized
        if (
            country_term
            in row[
                "country_name"
            ].casefold()
            and 2026
            in row["seasons"]
        )
    ]

    print(
        f"{country_term.upper():<10}:",
        len(rows),
    )

    for row in rows:
        print(
            f"    {row['id']} | "
            f"{row['name']} | "
            f"{row['first_season']}"
            f"–{row['last_season']}"
        )


print()
print("=" * 120)
print("REQUEST / QUOTA AUDIT")
print("=" * 120)

print(
    "requests used:",
    len(pages),
)

print(
    "final response remaining:",
    (
        r.headers.get(
            "x-ratelimit-requests-remaining"
        )
        if "r" in globals()
        else first_response.headers.get(
            "x-ratelimit-requests-remaining"
        )
    ),
)

print(
    "artifact:",
    outdir,
)
