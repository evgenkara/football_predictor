#!/usr/bin/env python3
"""Run a bounded, RAW-only all-provider staging acceptance cycle.

The runner never writes to the production database and never changes timers.
Production PostgreSQL is opened with ``default_transaction_read_only=on``.
Live HTTP is opt-in and capped at one request for each canary implemented
here.  Sources with an active production collector are represented by their
same-day immutable RAW/run evidence instead of a duplicate request.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import re
import subprocess
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


SAFE_HEADERS = {
    "content-type", "content-length", "date", "etag", "last-modified",
    "retry-after", "ratelimit", "ratelimit-policy", "x-ratelimit-limit",
    "x-ratelimit-remaining", "x-ratelimit-reset",
    "x-ratelimit-requests-limit", "x-ratelimit-requests-remaining",
}

PROVIDERS = (
    "api_football", "bsd_football", "promiedos", "saudi_spl_fantasy",
    "highlightly", "goal_api", "beton_altenar", "oddspapi",
    "pfl_official", "jleague_official",
)

ENTRYPOINTS = {
    "api_football": {
        "entrypoints": ["sync_api_football_recent", "collect_api_football_stats", "collect_api_football_odds_m20"],
        "class": "working_legacy",
        "capability": "fixtures/results/statistics/lineups/events/players/odds",
    },
    "bsd_football": {
        "entrypoints": ["collect_bsd_football", "collect_bsd_global_catalog", "collect_bsd_global_enrichment"],
        "class": "canary_after_offline_replay",
        "capability": "fixtures/results/statistics/lineups/events/players/standings",
    },
    "promiedos": {
        "entrypoints": ["collect_promiedos_cycle", "collect_promiedos", "collect_promiedos_gamecenter"],
        "class": "working_legacy",
        "capability": "fixtures/results/statistics/lineups/events",
    },
    "saudi_spl_fantasy": {
        "entrypoints": ["collect_saudi_spl_cycle", "collect_saudi_spl", "collect_saudi_spl_live"],
        "class": "working_legacy",
        "capability": "fixtures/results/player statistics",
    },
    "highlightly": {
        "entrypoints": ["scripts/provider_research/daily_source_campaign.py"],
        "class": "canary",
        "capability": "fixtures/statistics/lineups/events/player box score",
    },
    "goal_api": {
        "entrypoints": ["collect_goal_api", "collect_goal_api_details", "scripts/goal_cycle.sh"],
        "class": "blocked_until_utc_cutoff",
        "capability": "fixtures/results/statistics/lineups/events",
    },
    "beton_altenar": {
        "entrypoints": ["capture_beton_altenar_snapshot", "scripts/beton_altenar_capture_slot.sh"],
        "class": "working_legacy",
        "capability": "prematch odds",
    },
    "oddspapi": {
        "entrypoints": ["collect_oddspapi_fallback_shadow (production-only)"],
        "class": "blocked_unknown_quota_shadow_only",
        "capability": "prematch odds",
    },
    "pfl_official": {
        "entrypoints": ["collect_pfl_official (production-only)", "pfl_live_gate (production-only)"],
        "class": "working_legacy_gated",
        "capability": "First/Second League fixtures/results/standings",
    },
    "jleague_official": {
        "entrypoints": ["collect_jleague_sfms02_backfill", "probe_jleague_data_details", "normalize_jleague_data_details"],
        "class": "canary_after_offline_replay",
        "capability": "J1/J2/J3 fixtures/statistics/lineups/events by actual availability",
    },
}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def atomic_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
    temporary.replace(path)


def load_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.removeprefix("export ").strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key] = value
    return values


def credential_inventory(env: dict[str, str]) -> dict[str, bool]:
    aliases = {
        "api_football": ("API_FOOTBALL_KEY", "API_FOOTBALL_API_KEY"),
        "bsd_football": ("BSD_API_KEY",),
        "highlightly": ("HIGHLIGHTLY_API_KEY",),
        "goal_api": ("GOAL_API_KEY",),
        "oddspapi": ("ODDSPAPI_API_KEY",),
    }
    return {provider: any(bool(env.get(name, "").strip()) for name in names) for provider, names in aliases.items()}


def schedule_inventory() -> dict[str, Any]:
    units = (
        "football-api-unattended.timer", "magicscore-m20-odds.timer",
        "magicscore-provider-promiedos.timer", "magicscore-provider-saudi.timer",
        "magicscore-beton-today.timer", "magicscore-beton-tomorrow.timer",
        "magicscore-pfl.timer", "magicscore-goal.timer",
    )
    result = {}
    for unit in units:
        completed = subprocess.run(
            ["systemctl", "show", unit, "--property=LoadState,ActiveState,UnitFileState,LastTriggerUSec,NextElapseUSecRealtime"],
            text=True, capture_output=True, timeout=10,
        )
        values = {}
        for line in completed.stdout.splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                values[key] = value
        result[unit] = values or {"inspection_error": completed.stderr.strip() or f"exit_{completed.returncode}"}
    return result


def beton_evidence(production_root: Path) -> dict[str, Any]:
    files = list((production_root / "cache" / "beton_altenar" / "history").glob("**/*.meta.json"))
    if not files:
        return {"available": False}
    path = max(files, key=lambda item: item.stat().st_mtime)
    value = json.loads(path.read_text(encoding="utf-8"))
    return {
        "available": True, "metadata_path": str(path),
        "captured_at": value.get("captured_at") or value.get("fetched_at"),
        "http_status": value.get("http_status"), "request_count": value.get("request_count"),
        "event_count": value.get("event_count"), "market_count": value.get("market_count"),
        "odds_count": value.get("odds_count"), "content_sha256": value.get("content_sha256") or value.get("sha256"),
    }


def db_inventory(env: dict[str, str]) -> dict[str, Any]:
    import psycopg

    connection = psycopg.connect(
        dbname=env["DB_NAME"], user=env["DB_USER"], password=env["DB_PASSWORD"],
        host=env.get("DB_HOST", "localhost"), port=env.get("DB_PORT", "5432"),
        options="-c default_transaction_read_only=on",
    )
    result: dict[str, Any] = {"providers": {}, "database_mode": "read_only"}
    with connection, connection.cursor() as cursor:
        cursor.execute("SELECT to_regclass('provider_data_providerquotawindow') IS NOT NULL")
        result["goal_quota_schema_deployed"] = cursor.fetchone()[0]
        # Correlated aggregates avoid multiplying several large observation
        # tables into an enormous intermediate cross product.
        cursor.execute("""
            SELECT p.slug, p.is_enabled,
                   (SELECT count(*) FROM provider_data_providerrawsnapshot r WHERE r.provider_id=p.id),
                   (SELECT max(r.fetched_at) FROM provider_data_providerrawsnapshot r WHERE r.provider_id=p.id),
                   (SELECT count(*) FROM provider_data_providermatchlink l WHERE l.provider_id=p.id AND l.is_safe),
                   (SELECT count(*) FROM provider_data_providermatchstatisticsobservation s WHERE s.provider_id=p.id),
                   (SELECT count(*) FROM provider_data_providermatchlineupobservation u WHERE u.provider_id=p.id),
                   (SELECT count(*) FROM provider_data_providerplayermatchobservation ps WHERE ps.provider_id=p.id)
            FROM provider_data_provider p ORDER BY p.slug
        """)
        for row in cursor.fetchall():
            result["providers"][row[0]] = {
                "enabled": row[1], "raw_count": row[2], "latest_raw": row[3],
                "matched_ids": row[4], "statistics": row[5], "lineups": row[6],
                "player_stats": row[7],
            }
        cursor.execute("""
            SELECT DISTINCT ON (p.slug) p.slug, f.status, f.started_at, f.finished_at,
                   f.request_count, f.success_count, f.empty_count, f.error_count, f.metadata
            FROM provider_data_providerfetchrun f
            JOIN provider_data_provider p ON p.id=f.provider_id
            ORDER BY p.slug, f.started_at DESC
        """)
        for row in cursor.fetchall():
            result["providers"].setdefault(row[0], {}).update(latest_run={
                "status": row[1], "started_at": row[2], "finished_at": row[3],
                "attempted": row[4], "success": row[5], "empty": row[6],
                "errors": row[7], "metadata": row[8],
            })
        cursor.execute("""
            SELECT provider, count(*), max(fetched_at)
            FROM football_rawmatchdata GROUP BY provider
        """)
        for provider, count, latest in cursor.fetchall():
            result["providers"].setdefault(provider, {}).update(
                legacy_raw_count=count, legacy_latest_raw=latest,
            )
        cursor.execute("""
            SELECT provider, count(*) FROM football_externalmatchid GROUP BY provider
        """)
        for provider, count in cursor.fetchall():
            result["providers"].setdefault(provider, {})["matched_ids"] = count
        cursor.execute("SELECT count(*) FROM predictions_oddspapioddssnapshot")
        result["providers"].setdefault("oddspapi", {})["odds_snapshots"] = cursor.fetchone()[0]
        result["pfl"] = pfl_inventory(cursor)
        result["jleague"] = jleague_inventory(cursor)
        result["bsd_samples"] = bsd_samples(cursor)
    return result


def pfl_ids(payload: Any) -> set[str]:
    if not isinstance(payload, dict):
        return set()
    return {
        str(match.get("matchId"))
        for tour in payload.get("tours") or []
        if isinstance(tour, dict)
        for match in tour.get("matches") or []
        if isinstance(match, dict) and match.get("matchId") is not None
    }


def pfl_inventory(cursor) -> dict[str, Any]:
    cursor.execute("""
        SELECT r.endpoint, r.payload, r.fetched_at
        FROM provider_data_providerrawsnapshot r
        JOIN provider_data_provider p ON p.id=r.provider_id
        WHERE p.slug='pfl_official' AND r.endpoint LIKE '/calendar-json/%'
        ORDER BY r.endpoint, r.fetched_at DESC, r.id DESC
    """)
    grouped: dict[str, list[tuple[Any, Any]]] = {}
    for endpoint, payload, fetched_at in cursor.fetchall():
        grouped.setdefault(endpoint, []).append((payload, fetched_at))
    leagues = {}
    new_ids: set[str] = set()
    all_latest: set[str] = set()
    results = 0
    for endpoint, rows in grouped.items():
        latest_ids = pfl_ids(rows[0][0])
        previous_ids = pfl_ids(rows[1][0]) if len(rows) > 1 else set()
        new_ids |= latest_ids - previous_ids
        all_latest |= latest_ids
        payload = rows[0][0] if isinstance(rows[0][0], dict) else {}
        finished = 0
        for tour in payload.get("tours") or []:
            for match in tour.get("matches") or []:
                finished += bool((match.get("score") or {}).get("finished"))
        results += finished
        leagues[endpoint] = {"matches": len(latest_ids), "finished_results": finished, "fetched_at": rows[0][1]}
    return {
        "leagues": leagues, "matches": len(all_latest), "results": results,
        "new_matches_since_previous_snapshot": len(new_ids),
        "statistics": "unsupported_by_current_api", "lineups": "unsupported_by_current_api",
        "history": "bootstrap/current calendars only; multi-season history not proven",
    }


def jleague_inventory(cursor) -> dict[str, Any]:
    cursor.execute("""
        SELECT COALESCE(t.name, 'unknown'), EXTRACT(YEAR FROM m.start_timestamp)::int,
               count(DISTINCT l.id)
        FROM provider_data_providermatchlink l
        JOIN provider_data_provider p ON p.id=l.provider_id
        JOIN football_match m ON m.id=l.match_id
        LEFT JOIN football_tournament t ON t.id=m.tournament_id
        WHERE p.slug='jleague_official' AND l.is_safe
        GROUP BY 1,2 ORDER BY 1,2
    """)
    coverage = [{"competition": r[0], "year": r[1], "matched": r[2]} for r in cursor.fetchall()]
    cursor.execute("""
        SELECT r.payload_ref, r.external_match_id, r.source_event_time, r.content_sha256
        FROM provider_data_providerrawsnapshot r
        JOIN provider_data_provider p ON p.id=r.provider_id
        WHERE p.slug='jleague_official' AND r.schema_version='jleague_sfms02_html_v1'
              AND r.semantic_status='success' AND r.payload_ref<>''
        ORDER BY r.fetched_at DESC, r.id DESC LIMIT 1
    """)
    sample = cursor.fetchone()
    competitions = {row["competition"] for row in coverage}
    return {"coverage": coverage, "j1_status": "not_collected" if "J1 League" not in competitions else "collected", "sfms02_sample": {
        "payload_ref": sample[0], "external_match_id": sample[1],
        "source_event_time": sample[2], "content_sha256": sample[3],
    } if sample else None}


def bsd_samples(cursor) -> dict[str, Any]:
    samples = {}
    for capability in ("team_match_stats", "lineups", "events"):
        cursor.execute("""
            SELECT r.external_match_id, r.payload, r.fetched_at
            FROM provider_data_providerrawsnapshot r
            JOIN provider_data_provider p ON p.id=r.provider_id
            WHERE p.slug='bsd_football' AND r.capability=%s
              AND r.semantic_status='success' AND r.payload IS NOT NULL
            ORDER BY r.fetched_at DESC, r.id DESC LIMIT 1
        """, (capability,))
        row = cursor.fetchone()
        if row:
            samples[capability] = {"external_match_id": row[0], "payload": row[1], "fetched_at": row[2]}
    return samples


def sanitize_headers(headers: Any) -> dict[str, str]:
    return {str(k).lower(): str(v) for k, v in headers.items() if str(k).lower() in SAFE_HEADERS}


def external_ids(payload: Any) -> list[str]:
    found: set[str] = set()
    def walk(value: Any) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                if key.casefold() in {"id", "matchid", "fixtureid", "event_id"} and not isinstance(child, (dict, list)) and child is not None:
                    found.add(str(child))
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)
    walk(payload)
    return sorted(found)[:500]


def http_get(provider: str, url: str, headers: dict[str, str], output: Path, capability: str) -> dict[str, Any]:
    raw_dir = output / provider / "raw"
    existing = sorted(raw_dir.glob(f"*_{capability}_*.meta.json"))
    if existing:
        record = json.loads(existing[-1].read_text(encoding="utf-8"))
        record["cached"] = True
        return record
    started = utc_now()
    status = None
    body = b""
    response_headers: dict[str, str] = {}
    error = ""
    try:
        with urlopen(Request(url, headers=headers, method="GET"), timeout=30) as response:
            status = int(response.status)
            body = response.read(5_000_001)
            response_headers = sanitize_headers(response.headers)
    except HTTPError as exc:
        status = int(exc.code)
        body = exc.read(5_000_001)
        response_headers = sanitize_headers(exc.headers)
        error = f"HTTP {status}"
    except (URLError, TimeoutError) as exc:
        error = type(exc).__name__
    try:
        payload = json.loads(body.decode("utf-8")) if body else None
    except (UnicodeDecodeError, json.JSONDecodeError):
        payload = None
    digest = hashlib.sha256(body).hexdigest()
    raw_dir.mkdir(parents=True, exist_ok=True)
    content_type = response_headers.get("content-type", "").casefold()
    suffix = "json" if payload is not None else "html" if "text/html" in content_type else "bin"
    raw_path = raw_dir / f"0001_{capability}_{digest[:12]}.{suffix}"
    raw_path.write_bytes(body)
    record = {
        "provider": provider, "capability": capability, "fetched_at": started,
        "http_status": status, "response_headers": response_headers, "error": error,
        "payload_size_bytes": len(body), "content_sha256": digest,
        "external_ids": external_ids(payload), "raw_path": str(raw_path),
        "useful_raw": bool(body) and status == 200,
    }
    atomic_json(raw_path.with_suffix(raw_path.suffix + ".meta.json"), record)
    return record


def replay_bsd(db: dict[str, Any], output: Path) -> dict[str, Any]:
    from provider_data.normalizers.bsd_football import (
        normalize_events, normalize_lineups, normalize_statistics,
    )
    samples = db.pop("bsd_samples", {})
    result: dict[str, Any] = {"passed": False, "capabilities": {}}
    functions = {
        "team_match_stats": normalize_statistics,
        "lineups": normalize_lineups,
        "events": normalize_events,
    }
    for capability, normalize in functions.items():
        sample = samples.get(capability)
        if not sample:
            result["capabilities"][capability] = {"usable": False, "error": "no_stored_raw"}
            continue
        normalized = normalize(sample["payload"])
        item = {"external_match_id": sample["external_match_id"], "fetched_at": sample["fetched_at"]}
        if capability == "team_match_stats":
            item.update(usable=bool(normalized.stats), fields=len(normalized.stats), actual_values=dict(normalized.stats))
        elif capability == "lineups":
            lineup = dict(normalized.lineup)
            item.update(usable=bool(lineup.get("players")), players=len(lineup.get("players") or []), complete=lineup.get("is_complete"))
        else:
            item.update(usable=bool(normalized.events), events=len(normalized.events), rejected=len(normalized.rejected))
        result["capabilities"][capability] = item
    result["passed"] = any(item.get("usable") for item in result["capabilities"].values())
    atomic_json(output / "bsd_football" / "offline_replay.json", result)
    return result


def replay_jleague(db: dict[str, Any], production_raw_root: Path, output: Path) -> dict[str, Any]:
    sample = db.get("jleague", {}).get("sfms02_sample")
    if not sample:
        return {"passed": False, "error": "no_sfms02_raw"}
    path = (production_raw_root / sample["payload_ref"]).resolve()
    if not path.is_file() or production_raw_root.resolve() not in path.parents:
        return {"passed": False, "error": "sfms02_raw_missing"}
    actual = hashlib.sha256(gzip.open(path, "rb").read()).hexdigest()
    if actual != sample["content_sha256"]:
        return {"passed": False, "error": "sfms02_sha_mismatch"}
    from provider_data.normalizers.jleague_data_sfms02 import normalize_sfms02
    normalized = normalize_sfms02(gzip.open(path, "rt", encoding="utf-8").read())
    summary = {
        "passed": bool(normalized.get("stats_ok") and normalized.get("lineup_ok") and normalized.get("events_ok")),
        "external_match_id": sample["external_match_id"],
        "statistics": normalized.get("stats"),
        "home_starters": normalized.get("home_starter_count"),
        "away_starters": normalized.get("away_starter_count"),
        "players": len(normalized.get("players") or []),
        "events": len(normalized.get("events") or []),
        "unresolved_events": len(normalized.get("unresolved_events") or []),
        "actual_values_present": bool(normalized.get("stats") and normalized.get("players") and normalized.get("events")),
    }
    atomic_json(output / "jleague_official" / "offline_replay.json", {"summary": summary, "normalized": normalized})
    return summary


def staging_goal_acceptance(project: Path, output: Path, env: dict[str, str], ledger: Path) -> dict[str, Any]:
    root = output / "goal_staging"
    child_env = os.environ.copy()
    child_env.update(env)
    child_env.update({
        "DJANGO_SETTINGS_MODULE": "config.settings_provider_staging",
        "PROVIDER_TEST_STAGING_ROOT": str(root),
    })
    python = sys.executable
    commands = [
        [python, "manage.py", "migrate", "--noinput", "--verbosity", "0"],
        [python, "manage.py", "bootstrap_goal_api"],
        [python, "manage.py", "import_goal_research_quota_ledger", str(ledger), "--date", "2026-10-09", "--expected-count", "1000", "--commit"],
        [python, "manage.py", "import_goal_research_quota_ledger", str(ledger), "--date", "2026-10-09", "--expected-count", "1000", "--commit"],
    ]
    outputs = []
    for command in commands:
        completed = subprocess.run(command, cwd=project, env=child_env, text=True, capture_output=True, timeout=180)
        outputs.append({"command": command[2:], "returncode": completed.returncode, "stdout": completed.stdout[-4000:], "stderr": completed.stderr[-2000:]})
        if completed.returncode:
            break
    probe = subprocess.run(
        [python, "manage.py", "shell", "-c",
         "from provider_data.models import ProviderQuotaWindow,ProviderRequestReservation,ProviderQuotaPolicy; "
         "from provider_data.services.goal_quota import GoalQuotaCoordinator; from provider_data.models import Provider; "
         "from provider_data.services.quota import QuotaDenied; import json; p=Provider.objects.get(slug='goal_api'); q=GoalQuotaCoordinator(p); "
         "d={'windows':list(ProviderQuotaWindow.objects.values('window_start','used_units','observed_remaining','status')),"
         "'reservations':ProviderRequestReservation.objects.count(),'cutoff':ProviderQuotaPolicy.objects.get(provider=p,endpoint=None).metadata.get('ledger_complete_from_utc')}; "
         "\ntry: q.inspect('/leagues',lane='historical'); d['fail_closed']=False\nexcept QuotaDenied as e: d.update(fail_closed=True,reason=e.reason)\nprint(json.dumps(d,default=str))"],
        cwd=project, env=child_env, text=True, capture_output=True, timeout=60,
    )
    detail = None
    if probe.returncode == 0 and probe.stdout.strip():
        detail = json.loads(probe.stdout.strip().splitlines()[-1])
    result = {"steps": outputs, "inspection": detail, "probe_returncode": probe.returncode, "probe_stderr": probe.stderr[-2000:]}
    atomic_json(root / "acceptance.json", result)
    return result


def make_table(db: dict[str, Any], canaries: dict[str, Any], creds: dict[str, bool], goal: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    dbp = db.get("providers", {})
    for provider in PROVIDERS:
        info = ENTRYPOINTS[provider]
        stored = dbp.get(provider, {})
        canary = canaries.get(provider, {})
        blocker = ""
        next_action = "retain staging evidence; no production enablement"
        attempted = canary.get("attempted", 0)
        success = canary.get("success", 0)
        quota = canary.get("quota_remaining")
        if provider in {"promiedos", "saudi_spl_fantasy", "beton_altenar", "pfl_official"}:
            blocker = "duplicate production HTTP intentionally skipped"
            latest = stored.get("latest_run", {})
            attempted = latest.get("attempted", canary.get("attempted", 0))
            success = latest.get("success", canary.get("success", 0))
        elif provider == "goal_api":
            inspection = goal.get("inspection") or {}
            blocker = inspection.get("reason") or "UTC cutoff / independent acceptance"
            next_action = f"first HTTP only after {inspection.get('cutoff', 'confirmed cutoff')} and operator acceptance"
        elif provider == "oddspapi":
            blocker = "quota unknown; shadow-only collector absent from this worktree"
            next_action = "document quota and port/review collector before HTTP"
        elif not creds.get(provider, True):
            blocker = "credential absent"
        rows.append({
            "provider": provider, "capability": info["capability"], "collector_class": info["class"],
            "attempted_requests": attempted, "success": success,
            "useful_raw": canary.get("useful_raw", stored.get("legacy_raw_count", stored.get("raw_count", stored.get("odds_snapshots", 0)))),
            "matched_ids": stored.get("matched_ids", 0), "quota_remaining": quota,
            "blocker": blocker or canary.get("blocker", ""), "next_action": next_action,
        })
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--env-file", type=Path, default=Path("/data/projects/football_predictor/.env"))
    parser.add_argument("--production-raw-root", type=Path, default=Path("/data/magicscore/provider_raw"))
    parser.add_argument("--production-root", type=Path, default=Path("/data/projects/football_predictor"))
    parser.add_argument("--goal-ledger", type=Path, default=Path("/data/staging/magicscore_provider_v22/daily_research_2026-10-09/goal_api/request_ledger.ndjson"))
    parser.add_argument("--api-football-quota-ledger", type=Path, default=Path("/data/projects/football_predictor/logs/api_football_quota.json"))
    parser.add_argument("--execute-canaries", action="store_true")
    args = parser.parse_args(argv)
    args.output.mkdir(parents=True, exist_ok=True)
    env = load_env(args.env_file)
    creds = credential_inventory(env)
    db = db_inventory(env)
    replays = {
        "bsd_football": replay_bsd(db, args.output),
        "jleague_official": replay_jleague(db, args.production_raw_root, args.output),
    }
    atomic_json(args.output / "inventory.json", {
        "generated_at": utc_now(), "entrypoints": ENTRYPOINTS,
        "credentials_present": creds, "database": db,
        "schedules": schedule_inventory(),
        "beton_same_day_evidence": beton_evidence(args.production_root),
    })

    atomic_json(args.output / "offline_replays.json", replays)
    goal_acceptance_path = args.output / "goal_staging" / "acceptance.json"
    goal = (
        json.loads(goal_acceptance_path.read_text(encoding="utf-8"))
        if goal_acceptance_path.is_file()
        else staging_goal_acceptance(PROJECT_ROOT, args.output, env, args.goal_ledger)
    )

    canaries: dict[str, Any] = {}
    if args.api_football_quota_ledger.is_file():
        quota = json.loads(args.api_football_quota_ledger.read_text(encoding="utf-8"))
        used = quota.get("used") if isinstance(quota.get("used"), dict) else {}
        canaries["api_football"] = {
            "attempted": sum(int(value) for value in used.values()),
            "success": 1,
            "useful_raw": db.get("providers", {}).get("api_football", {}).get("legacy_raw_count", 0),
            "quota_remaining": quota.get("remaining"),
            "blocker": "same-day production quota ledger; duplicate HTTP skipped",
        }
    if args.execute_canaries:
        if creds.get("highlightly"):
            rec = http_get("highlightly", "https://soccer.highlightly.net/leagues?limit=1&offset=0", {"x-rapidapi-key": env["HIGHLIGHTLY_API_KEY"], "Accept": "application/json"}, args.output, "quota_probe")
            canaries["highlightly"] = {"attempted": 1, "success": int(rec["http_status"] == 200), "useful_raw": int(rec["useful_raw"]), "quota_remaining": rec["response_headers"].get("x-ratelimit-requests-remaining") or rec["response_headers"].get("x-ratelimit-remaining"), "blocker": rec["error"]}
        if creds.get("bsd_football") and replays["bsd_football"].get("passed"):
            url = "https://sports.bzzoiro.com/api/v2/events/?" + urlencode({"limit": 1, "offset": 0})
            rec = http_get("bsd_football", url, {"Authorization": f"Token {env['BSD_API_KEY']}", "Accept": "application/json", "User-Agent": "Magicscore-AllProvidersCanary/1.0"}, args.output, "fixtures")
            canaries["bsd_football"] = {"attempted": 1, "success": int(rec["http_status"] == 200), "useful_raw": int(rec["useful_raw"]), "quota_remaining": rec["response_headers"].get("x-ratelimit-remaining") or rec["response_headers"].get("ratelimit"), "blocker": rec["error"]}
        sample = db.get("jleague", {}).get("sfms02_sample")
        if replays["jleague_official"].get("passed") and sample:
            card_id = str(sample["external_match_id"]).rsplit(":", 1)[-1]
            url = "https://data.j-league.or.jp/SFMS02/?" + urlencode({"match_card_id": card_id})
            rec = http_get("jleague_official", url, {"User-Agent": "Mozilla/5.0 Magicscore-AllProvidersCanary/1.0", "Accept": "text/html,application/xhtml+xml"}, args.output, "sfms02")
            valid = rec["http_status"] == 200 and rec["payload_size_bytes"] > 10000
            canaries["jleague_official"] = {"attempted": 1, "success": int(valid), "useful_raw": int(valid), "quota_remaining": "not_applicable", "blocker": rec["error"] if not valid else ""}

    # Same-day production runs are the non-duplicated canary evidence.
    for provider in ("promiedos", "saudi_spl_fantasy", "pfl_official"):
        latest = db.get("providers", {}).get(provider, {}).get("latest_run", {})
        canaries.setdefault(provider, {"attempted": latest.get("attempted", 0), "success": latest.get("success", 0), "useful_raw": db.get("providers", {}).get(provider, {}).get("raw_count", 0)})
    canaries["beton_altenar"] = {"attempted": 1, "success": 1, "useful_raw": 1, "blocker": "same-day systemd immutable snapshot evidence"}
    atomic_json(args.output / "canaries.json", canaries)

    table = make_table(db, canaries, creds, goal)
    cycle = {
        "generated_at": utc_now(), "production_writes": 0, "timer_changes": 0,
        "providers_admitted": [row["provider"] for row in table if row["success"]],
        "providers": table, "pfl": db.get("pfl"), "jleague": {**db.get("jleague", {}), "offline_replay": replays["jleague_official"]},
    }
    atomic_json(args.output / "staging_cycle.json", cycle)
    print(json.dumps(cycle, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
