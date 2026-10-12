import getpass
import json
import os
import time
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

BASE = "https://live-football-api.com/api/v1"
KEY = os.environ.get("LIVE_FOOTBALL_API_KEY") or getpass.getpass(
    "Live Football API key (hidden): "
)
if not KEY.strip():
    raise SystemExit("API key missing")

NOW = datetime.now(ZoneInfo("Europe/Kyiv"))
ROOT = Path("artifacts/provider_audits") / (
    "lfa_p0_" + NOW.strftime("%Y%m%dT%H%M%S")
)
ROOT.mkdir(parents=True, exist_ok=True)
ROOT.chmod(0o700)

budget = 11
calls = 0

def fetch(endpoint, **params):
    global calls
    if calls >= budget:
        return {}

    calls += 1
    time.sleep(0.8)

    try:
        r = requests.get(
            BASE + "/" + endpoint,
            params={"api_key": KEY, "lang": "en", **params},
            timeout=(5, 30),
            allow_redirects=False,
        )
        if r.status_code != 200:
            print(endpoint, "HTTP", r.status_code)
            return {}

        obj = r.json()
    except (requests.RequestException, ValueError) as exc:
        print(endpoint, "ERROR", type(exc).__name__)
        return {}

    if not isinstance(obj, dict):
        print(endpoint, "INVALID JSON ROOT")
        return {}

    name = f"{calls:02d}_{endpoint}.json"
    path = ROOT / name

    with path.open("w", encoding="utf-8") as f:
        os.chmod(path, 0o600)
        json.dump(obj, f, ensure_ascii=False, indent=2)

    print(
        endpoint,
        "success=", obj.get("success"),
        "credits_remaining=", obj.get("credits_remaining"),
        "bytes=", path.stat().st_size,
    )

    if obj.get("success") is False:
        print("  API ERROR:", str(obj.get("message", ""))[:100])
        return {}

    return obj.get("data") or {}

def list_field(value, key):
    if not isinstance(value, dict):
        return []
    v = value.get(key)
    return v if isinstance(v, list) else []

def status(m):
    s = m.get("status") or {}
    if not isinstance(s, dict):
        return str(s)
    return str(s.get("status") or s.get("state") or "")

print("=" * 75)
print("LIVE FOOTBALL API — P0 FORENSIC AUDIT")
print("MAX REQUESTS:", budget)
print("NO CANONICAL / DATABASE WRITES")
print("=" * 75)

all_matches = []

for day in [
    NOW.date(),
    NOW.date() - timedelta(days=1),
    NOW.date() - timedelta(days=1461),
]:
    d = fetch("matches", date=day.isoformat())
    matches = list_field(d, "matches")
    all_matches.extend(matches)

    leagues = {
        str((m.get("league") or {}).get("id"))
        for m in matches if isinstance(m, dict)
    }
    countries = {
        str((m.get("league") or {}).get("country"))
        for m in matches if isinstance(m, dict)
    }

    print(
        "DATE", day,
        "matches=", len(matches),
        "leagues=", len(leagues),
        "countries=", len(countries),
    )

catalog = fetch("leagues")
countries = list_field(catalog, "data")
total_leagues = sum(
    len(list_field(c, "leagues"))
    for c in countries if isinstance(c, dict)
)
print("CATALOG countries=", len(countries),
      "leagues=", total_leagues)

valid = [
    m for m in all_matches
    if isinstance(m, dict)
    and m.get("id")
    and isinstance(m.get("home"), dict)
    and isinstance(m.get("away"), dict)
]

finished = [
    m for m in valid
    if status(m).lower() in (
        "finished", "ft", "postgame", "ended"
    ) or str((m.get("status") or {}).get("state", "")).lower()
    == "postgame"
]

match = (finished or valid or [None])[0]

if match:
    match_id = str(match["id"])
    print("\nSELECTED MATCH")
    print(
        match_id,
        (match["home"]).get("name"),
        "-",
        (match["away"]).get("name"),
        "status=", status(match),
    )

    details = fetch("live_match_details", match_id=match_id)
    stats = list_field(details, "stats")
    events = list_field(details, "events")
    print("DETAIL stats=", len(stats),
          "events=", len(events),
          "stale=", details.get("stale"))
    print("STAT TYPES:", [
        x.get("type") for x in stats
        if isinstance(x, dict)
    ])

    lineup = fetch("lineups", match_id=match_id)
    for side in ("home", "away"):
        team = lineup.get(side) or {}
        print(
            "LINEUP", side,
            "starting=", len(list_field(team, "starting")),
            "subs=", len(list_field(team, "subs")),
        )

    injuries = fetch("injuries", match_id=match_id)
    print("INJURY FIELDS:", sorted(injuries.keys()))

    h2h = fetch("h2h", match_id=match_id)
    print("H2H FIELDS:", sorted(h2h.keys()))

    league_id = (match.get("league") or {}).get("id")
    if league_id:
        fixtures = fetch(
            "league_fixtures", league_id=league_id
        )
        weeks = list_field(fixtures, "weeks")
        print(
            "LEAGUE FIXTURES weeks=", len(weeks),
            "matches=", sum(
                len(list_field(w, "matches"))
                for w in weeks if isinstance(w, dict)
            ),
            "available_seasons=",
            fixtures.get("available_seasons"),
        )

        standings = fetch(
            "league_standings", league_id=league_id
        )
        print(
            "STANDINGS:",
            sorted(standings.keys())
        )

    team_id = match["home"].get("id")
    if team_id:
        team_matches = fetch(
            "team_matches", team_id=team_id
        )
        print(
            "TEAM HISTORY matches=",
            len(list_field(team_matches, "matches")),
            "available_seasons=",
            team_matches.get("available_seasons"),
        )

print("\nTOTAL REQUESTS:", calls, "/", budget)
print("RAW DIRECTORY:", ROOT)
print("P0 COMPLETE")
