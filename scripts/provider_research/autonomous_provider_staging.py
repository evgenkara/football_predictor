#!/usr/bin/env python3
"""Bounded one-shot scheduler tick for a 72-hour provider staging campaign.

The process never loops.  A separate, operator-enabled staging timer may call
it periodically.  State, locks, RAW and ledgers live below ``--output-root``;
production PostgreSQL is queried read-only and production collectors are never
invoked.  HTTP requires both an initialized campaign and ``--execute``.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = PROJECT_ROOT / "config" / "provider_staging_v1.json"
REQUIRED_PROVIDERS = {
    "api_football", "bsd_football", "promiedos", "saudi_spl_fantasy",
    "highlightly", "goal_api", "pfl_official", "jleague_official",
    "beton_altenar", "oddspapi",
}
SAFE_HEADERS = {
    "content-type", "content-length", "date", "etag", "last-modified",
    "retry-after", "ratelimit", "ratelimit-policy", "x-ratelimit-limit",
    "x-ratelimit-remaining", "x-ratelimit-reset",
    "x-ratelimit-requests-limit", "x-ratelimit-requests-remaining",
}
HIGHLIGHTLY_TARGETS = ((110563, 2026), (62056, 2026), (64609, 2026), (285018, 2020))
PROVIDER_SECRET_KEYS = {"BSD_API_KEY", "HIGHLIGHTLY_API_KEY", "GOAL_API_KEY", "ODDSPAPI_API_KEY"}


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def atomic_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def append_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def load_env(path: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    if not path.is_file():
        return result
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.removeprefix("export ").strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        result[key] = value
    return result


def load_config(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if value.get("schema_version") != 1:
        raise ValueError("unsupported configuration schema")
    providers = value.get("providers") or {}
    if set(providers) != REQUIRED_PROVIDERS:
        missing = sorted(REQUIRED_PROVIDERS - set(providers))
        extra = sorted(set(providers) - REQUIRED_PROVIDERS)
        raise ValueError(f"provider set mismatch: missing={missing} extra={extra}")
    campaign = value.get("campaign") or {}
    if not 1 <= int(campaign.get("duration_hours", 0)) <= 72:
        raise ValueError("duration_hours must be in 1..72")
    if not 1 <= int(campaign.get("max_requests_per_run", 0)) <= 25:
        raise ValueError("max_requests_per_run must be in 1..25")
    for slug, policy in providers.items():
        if policy.get("mode") not in {"production_evidence", "staging_http", "goal_canary", "oddspapi_canary", "blocked"}:
            raise ValueError(f"invalid mode for {slug}")
        if int(policy.get("interval_seconds", 0)) < 300:
            raise ValueError(f"unsafe interval for {slug}")
    return value


def sanitized_headers(headers: Any) -> dict[str, str]:
    return {str(k).lower(): str(v) for k, v in headers.items() if str(k).lower() in SAFE_HEADERS}


def discover_ids(payload: Any) -> list[str]:
    found: set[str] = set()
    def walk(value: Any) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                if key.casefold() in {"id", "matchid", "fixtureid", "event_id"} and child is not None and not isinstance(child, (dict, list)):
                    found.add(str(child))
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)
    walk(payload)
    return sorted(found)[:2000]


def timer_state(unit: str) -> dict[str, str]:
    try:
        done = subprocess.run(
            ["systemctl", "show", unit, "--property=LoadState,ActiveState,UnitFileState,LastTriggerUSec,NextElapseUSecRealtime"],
            text=True, capture_output=True, timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"inspection_error": type(exc).__name__}
    values = {}
    for line in done.stdout.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            values[key] = value
    if done.returncode and not values:
        values["inspection_error"] = (done.stderr.strip() or f"exit_{done.returncode}")[:500]
    return values


def production_schedule_snapshot(config: dict[str, Any]) -> dict[str, Any]:
    units = sorted({unit for policy in config["providers"].values() for unit in policy.get("production_timers", [])})
    return {unit: timer_state(unit) for unit in units}


def timer_is_active(value: dict[str, str]) -> bool:
    return value.get("ActiveState") == "active"


def provider_statuses(config: dict[str, Any], env: dict[str, str], timers: dict[str, Any], now: datetime) -> dict[str, Any]:
    result = {}
    for slug, policy in config["providers"].items():
        mode = policy["mode"]
        credential = policy.get("credential")
        active = [unit for unit in policy.get("production_timers", []) if timer_is_active(timers.get(unit, {}))]
        blocker = ""
        status = "READY"
        if mode == "blocked":
            status, blocker = "BLOCKED", policy.get("reason", "blocked by configuration")
        elif credential and not env.get(credential, "").strip():
            status, blocker = "BLOCKED", "credential_missing"
        elif mode == "production_evidence":
            status = "REUSE_PRODUCTION"
            if not active:
                blocker = "production_timer_not_confirmed_active"
        elif policy.get("require_timers_inactive") and active:
            status, blocker = "BLOCKED", "production_timer_active:" + ",".join(active)
        elif mode == "goal_canary" and now < parse_time(policy["not_before_utc"]):
            status, blocker = "BLOCKED", "utc_cutoff_not_reached"
        elif mode == "oddspapi_canary":
            status, blocker = "RUNTIME_GATED", "shared_quota_confirmation_required_before_http"
        result[slug] = {
            "mode": mode, "status": status, "blocker": blocker,
            "production_timers": policy.get("production_timers", []),
            "active_production_timers": active,
            "credential_present": bool(env.get(credential, "").strip()) if credential else None,
        }
    return result


def request_plan(adapter: str, *, slot: int, production_root: Path) -> list[dict[str, Any]]:
    if adapter == "bsd_recent":
        return [{
            "capability": "fixtures", "url": "https://sports.bzzoiro.com/api/v2/events/?limit=20&offset=0",
            "headers": {"Accept": "application/json", "User-Agent": "Magicscore-Staging/1.0"},
        }]
    if adapter == "highlightly_targeted":
        league, season = HIGHLIGHTLY_TARGETS[slot % len(HIGHLIGHTLY_TARGETS)]
        return [{
            "capability": "fixtures",
            "url": "https://soccer.highlightly.net/matches?" + urlencode({"leagueId": league, "season": season, "limit": 100, "offset": 0}),
            "headers": {"Accept": "application/json"}, "scope": {"league_id": league, "season": season},
        }]
    if adapter == "jleague_manifest":
        manifest_path = production_root / "artifacts/provider_forensics/jleague_sfms02_backfill_manifest_v1.json"
        if not manifest_path.is_file():
            return []
        rows = json.loads(manifest_path.read_text(encoding="utf-8")).get("rows") or []
        if not rows:
            return []
        row = rows[slot % len(rows)]
        card_id = str(row["match_card_id"])
        return [{
            "capability": "sfms02", "url": "https://data.j-league.or.jp/SFMS02/?" + urlencode({"match_card_id": card_id}),
            "headers": {"Accept": "text/html,application/xhtml+xml", "User-Agent": "Mozilla/5.0 Magicscore-Staging/1.0"},
            "external_match_id": row.get("external_match_id"),
            "scope": {"league": row.get("tournament"), "year": str(row.get("kickoff", ""))[:4]},
        }]
    raise ValueError(f"unknown adapter: {adapter}")


def request_fingerprint(provider: str, url: str, slot: int) -> str:
    return hashlib.sha256(json.dumps([provider, url, slot], separators=(",", ":")).encode()).hexdigest()


def read_ledger(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def daily_attempts(records: list[dict[str, Any]], provider: str, now: datetime) -> int:
    day = now.date().isoformat()
    return sum(row.get("provider") == provider and str(row.get("attempted_at", "")).startswith(day) for row in records)


def raw_usage(records: list[dict[str, Any]]) -> int:
    return sum(int(row.get("payload_size_bytes") or 0) for row in records)


def execute_request(provider: str, spec: dict[str, Any], *, env: dict[str, str], output: Path,
                    slot: int, timeout: float, byte_limit: int) -> dict[str, Any]:
    headers = dict(spec.get("headers") or {})
    if provider == "bsd_football":
        headers["Authorization"] = "Token " + env["BSD_API_KEY"]
    elif provider == "highlightly":
        headers["x-rapidapi-key"] = env["HIGHLIGHTLY_API_KEY"]
    fingerprint = request_fingerprint(provider, spec["url"], slot)
    attempted_at = utc_now()
    status = None
    body = b""
    safe_headers: dict[str, str] = {}
    error = ""
    try:
        with urlopen(Request(spec["url"], headers=headers, method="GET"), timeout=timeout) as response:
            status = int(response.status)
            body = response.read(byte_limit + 1)
            safe_headers = sanitized_headers(response.headers)
    except HTTPError as exc:
        status = int(exc.code)
        body = exc.read(byte_limit + 1)
        safe_headers = sanitized_headers(exc.headers)
        error = f"HTTP_{status}"
    except (URLError, TimeoutError, OSError) as exc:
        error = type(exc).__name__
    truncated = len(body) > byte_limit
    if truncated:
        body = body[:byte_limit]
        error = "raw_byte_limit_exceeded"
    digest = hashlib.sha256(body).hexdigest()
    content_type = safe_headers.get("content-type", "").casefold()
    suffix = "html" if "html" in content_type else "json" if "json" in content_type else "bin"
    rel = Path("raw") / provider / attempted_at.date().isoformat() / f"{fingerprint[:12]}_{digest[:12]}.{suffix}"
    target = output / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        target.write_bytes(body)
    payload = None
    if suffix == "json" and body:
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            error = error or "invalid_json"
    record = {
        "provider": provider, "attempted_at": iso(attempted_at), "slot": slot,
        "request_fingerprint": fingerprint, "capability": spec["capability"],
        "scope": spec.get("scope", {}), "external_match_id": spec.get("external_match_id"),
        "http_status": status, "response_headers": safe_headers, "error": error,
        "payload_size_bytes": len(body), "content_sha256": digest, "raw_path": str(rel),
        "truncated": truncated, "external_ids": discover_ids(payload),
        "raw_usable": bool(body) and status == 200 and not truncated,
        "normalized": False, "production_admitted": False,
    }
    atomic_json(target.with_suffix(target.suffix + ".meta.json"), record)
    return record


def normalize_jleague_record(record: dict[str, Any], output: Path) -> dict[str, Any]:
    if record.get("provider") != "jleague_official" or not record.get("raw_usable"):
        return record
    try:
        import sys
        root_path = str(PROJECT_ROOT)
        if root_path not in sys.path:
            sys.path.insert(0, root_path)
        from provider_data.normalizers.jleague_data_sfms02 import normalize_sfms02
        normalized = normalize_sfms02((output / record["raw_path"]).read_text(encoding="utf-8"))
        quality = {
            "statistics_fields": len(normalized.get("stats") or {}),
            "lineup_players": len(normalized.get("players") or []),
            "events": len(normalized.get("events") or []),
            "xg_present": any("xg" in str(key).casefold() for key in (normalized.get("stats") or {})),
            "usable": bool(normalized.get("stats_ok") and normalized.get("lineup_ok") and normalized.get("events_ok")),
        }
        record["quality"] = quality
        record["normalized"] = quality["usable"]
        record.pop("normalization_error", None)
    except Exception as exc:  # audit must survive parser failures
        record["normalization_error"] = type(exc).__name__
    return record


def goal_canary(policy: dict[str, Any], *, env: dict[str, str], env_file: Path,
                output: Path, timeout: int, execute: bool) -> dict[str, Any]:
    goal_root = output / "goal"
    summary_path = goal_root / "goal_api" / "collection_summary.json"
    if summary_path.is_file() and json.loads(summary_path.read_text(encoding="utf-8")).get("requests_used", 0):
        return {"status": "COMPLETE", "reason": "canary_already_recorded", "summary": json.loads(summary_path.read_text(encoding="utf-8"))}
    if not execute:
        return {"status": "DUE", "reason": "execute_not_requested"}
    child = os.environ.copy()
    child.update({key: value for key, value in env.items() if key in PROVIDER_SECRET_KEYS})
    child.update({
        "DJANGO_SETTINGS_MODULE": "config.settings_provider_quota",
        "PROVIDER_REQUIRE_SHARED_QUOTA": "1",
    })
    commands = ([
        sys.executable, "scripts/provider_research/daily_source_campaign.py", "--provider", "goal_api",
        "--output-root", str(goal_root), "--env-file", str(env_file),
        "--goal-hard-limit", str(policy["max_requests_total"]),
        "--max-raw-bytes", str(policy["max_raw_bytes_per_run"]),
        "--timeout", "30", "--sleep", "0.5", "--execute",
    ],)
    steps = []
    for command in commands:
        done = subprocess.run(command, cwd=PROJECT_ROOT, env=child, text=True, capture_output=True, timeout=timeout)
        steps.append({"command": command[1:3], "returncode": done.returncode, "stdout": done.stdout[-2000:], "stderr": done.stderr[-2000:]})
        if done.returncode:
            return {"status": "BLOCKED", "reason": "goal_quota_or_transport_rejected", "steps": steps}
    summary = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.is_file() else {}
    if summary.get("requests_used"):
        atomic_json(goal_root / "targeted_collection_plan.json", {
            "status": "prepared_not_enabled",
            "requires_operator_acceptance": True,
            "production_timer_must_remain_disabled": True,
            "proposed_interval_seconds": 21600,
            "proposed_max_requests_per_utc_day": 20,
            "quota_reserve_units": 100,
            "scope": "fixtures for yesterday/today plus details only for independently reviewed target IDs",
            "identity_policy": "no automatic verified identity",
            "activation_gate": "review canary RAW, response ledger, quota remaining and useful detail rates",
            "canary_summary": summary,
        })
    return {"status": "COMPLETE" if summary.get("requests_used") else "BLOCKED", "summary": summary, "steps": steps}


def oddspapi_canary(policy: dict[str, Any], *, env: dict[str, str], output: Path,
                     timeout: int, execute: bool) -> dict[str, Any]:
    root = output / "oddspapi"
    checkpoint_path = root / "oddspapi" / "checkpoint.json"
    checkpoint = json.loads(checkpoint_path.read_text(encoding="utf-8")) if checkpoint_path.is_file() else {}
    if int(checkpoint.get("requests_used", 0)) >= int(policy["max_requests_total"]):
        return {"status": "COMPLETE", "reason": "canary_limit_recorded", "summary": checkpoint}
    if not execute:
        return {"status": "DUE", "reason": "execute_not_requested"}
    child = os.environ.copy()
    child.update({key: value for key, value in env.items() if key in PROVIDER_SECRET_KEYS})
    child.update({
        "DJANGO_SETTINGS_MODULE": "config.settings_provider_quota",
        "PROVIDER_REQUIRE_SHARED_QUOTA": "1",
    })
    command = [
        sys.executable, "manage.py", "collect_oddspapi_staging",
        "--output-root", str(root),
        "--max-requests", str(policy["max_requests_total"]),
        "--max-raw-bytes", str(policy["max_raw_bytes_per_run"]),
        "--timeout", "30", "--execute",
    ]
    done = subprocess.run(command, cwd=PROJECT_ROOT, env=child, text=True, capture_output=True, timeout=timeout)
    step = {"command": command[1:3], "returncode": done.returncode,
            "stdout": done.stdout[-2000:], "stderr": done.stderr[-2000:]}
    checkpoint = json.loads(checkpoint_path.read_text(encoding="utf-8")) if checkpoint_path.is_file() else {}
    if done.returncode:
        return {"status": "BLOCKED", "reason": "oddspapi_quota_or_transport_rejected", "steps": [step]}
    return {"status": "COMPLETE", "summary": checkpoint, "steps": [step]}


def merge_oddspapi_record(output: Path) -> int:
    checkpoint_path = output / "oddspapi" / "oddspapi" / "checkpoint.json"
    if not checkpoint_path.is_file():
        return 0
    record = json.loads(checkpoint_path.read_text(encoding="utf-8")).get("last_record")
    if not record:
        return 0
    destination = output / "audit" / "request_ledger.ndjson"
    reservation_id = record.get("quota_reservation_id")
    existing = {row.get("quota_reservation_id") for row in read_ledger(destination)}
    if reservation_id in existing:
        return 0
    append_json(destination, {
        **record,
        "request_fingerprint": f"oddspapi:reservation:{reservation_id}",
        "capability": "odds_fixture_board",
        "external_ids": [],
        "raw_usable": int(record.get("http_status") or 0) == 200,
    })
    return 1


def merge_goal_ledger(output: Path) -> int:
    source = output / "goal" / "goal_api" / "request_ledger.ndjson"
    destination = output / "audit" / "request_ledger.ndjson"
    if not source.is_file():
        return 0
    existing = {row.get("request_fingerprint") for row in read_ledger(destination)}
    imported = 0
    for row in read_ledger(source):
        identity = str(row.get("quota_reservation_id") or "") + ":" + str(row.get("content_sha256") or "")
        fingerprint = "goal:" + hashlib.sha256(identity.encode()).hexdigest()
        if fingerprint in existing:
            continue
        ids = row.get("external_ids") or {}
        if isinstance(ids, dict):
            ids = sorted({str(item) for values in ids.values() for item in (values or [])})
        common = {
            "provider": "goal_api", "attempted_at": row.get("fetched_at"),
            "request_fingerprint": fingerprint, "capability": row.get("capability"),
            "external_match_id": row.get("external_match_id"), "http_status": row.get("http_status"),
            "response_headers": row.get("response_headers") or {}, "error": "",
            "payload_size_bytes": row.get("payload_size_bytes") or 0,
            "content_sha256": row.get("content_sha256"), "raw_path": row.get("raw_path"),
            "external_ids": ids, "raw_usable": int(row.get("http_status") or 0) == 200,
            "normalized": False, "production_admitted": False,
            "quota_reservation_id": row.get("quota_reservation_id"), "source_ledger": str(source),
        }
        append_json(destination, common)
        existing.add(fingerprint)
        imported += 1
    return imported


def production_quality_snapshot(
    env: dict[str, str], output: Path, now: datetime,
    production_root: Path = Path("/data/projects/football_predictor"),
) -> dict[str, Any]:
    target = output / "quality" / f"production_evidence_{now.date().isoformat()}.json"
    if target.is_file():
        cached = json.loads(target.read_text(encoding="utf-8"))
        captured = cached.get("captured_at")
        if cached.get("available") and cached.get("schema_version") == 3 and captured:
            if (now - parse_time(captured)).total_seconds() < 21600:
                return cached
    required = ("DB_NAME", "DB_USER", "DB_PASSWORD")
    if not all(env.get(key) for key in required):
        return {"available": False, "error": "production_db_credentials_unavailable", "providers": {}}
    try:
        import psycopg
        connection = psycopg.connect(
            dbname=env["DB_NAME"], user=env["DB_USER"], password=env["DB_PASSWORD"],
            host=env.get("DB_HOST", "localhost"), port=env.get("DB_PORT", "5432"),
            options="-c default_transaction_read_only=on", connect_timeout=5,
        )
        result: dict[str, Any] = {"schema_version": 3, "available": True, "captured_at": iso(now), "database_mode": "read_only", "providers": {}}
        with connection, connection.cursor() as cursor:
            cursor.execute("""
                SELECT name FROM (VALUES
                  ('provider_data_providermatchstatisticsobservation'),
                  ('provider_data_providermatchlineupobservation'),
                  ('provider_data_providermatcheventobservation'),
                  ('predictions_oddspapioddssnapshot')
                ) AS candidate(name) WHERE to_regclass(name) IS NOT NULL
            """)
            tables = {row[0] for row in cursor.fetchall()}
            cursor.execute("SELECT slug FROM provider_data_provider ORDER BY slug")
            slugs = [row[0] for row in cursor.fetchall()]
            for slug in slugs:
                item: dict[str, Any] = {}
                cursor.execute("""
                    SELECT count(*), count(DISTINCT NULLIF(external_match_id,'')), max(fetched_at),
                           count(*) FILTER (WHERE semantic_status='success')
                    FROM provider_data_providerrawsnapshot r
                    JOIN provider_data_provider p ON p.id=r.provider_id WHERE p.slug=%s
                """, (slug,))
                item["raw_count"], item["unique_external_match_ids"], item["latest_raw"], item["successful_raw"] = cursor.fetchone()
                cursor.execute("""
                    SELECT count(*) FILTER (WHERE is_safe), count(*) FILTER (WHERE is_verified)
                    FROM provider_data_providermatchlink l
                    JOIN provider_data_provider p ON p.id=l.provider_id WHERE p.slug=%s
                """, (slug,))
                item["matched"], item["independently_verified"] = cursor.fetchone()
                cursor.execute("""
                    SELECT count(DISTINCT external_id) FROM provider_data_providerresolutionaudit a
                    JOIN provider_data_provider p ON p.id=a.provider_id
                    WHERE p.slug=%s AND a.entity_type='match' AND a.decision='ambiguous'
                """, (slug,))
                item["ambiguous"] = cursor.fetchone()[0]
                item.update(statistics=0, lineups=0, events=0, xg=0)
                if "provider_data_providermatchstatisticsobservation" in tables:
                    cursor.execute("""
                        SELECT count(*), count(*) FILTER (
                          WHERE stats::text ILIKE '%%expected_goal%%' OR stats::text ILIKE '%%"xg"%%'
                        ) FROM provider_data_providermatchstatisticsobservation s
                        JOIN provider_data_provider p ON p.id=s.provider_id WHERE p.slug=%s
                    """, (slug,))
                    item["statistics"], item["xg"] = cursor.fetchone()
                if "provider_data_providermatchlineupobservation" in tables:
                    cursor.execute("""
                        SELECT count(*) FROM provider_data_providermatchlineupobservation l
                        JOIN provider_data_provider p ON p.id=l.provider_id WHERE p.slug=%s
                    """, (slug,))
                    item["lineups"] = cursor.fetchone()[0]
                if "provider_data_providermatcheventobservation" in tables:
                    cursor.execute("""
                        SELECT count(*) FROM provider_data_providermatcheventobservation e
                        JOIN provider_data_provider p ON p.id=e.provider_id WHERE p.slug=%s
                    """, (slug,))
                    item["events"] = cursor.fetchone()[0]
                cursor.execute("""
                    SELECT count(*) FROM provider_data_providermatchlink own
                    JOIN provider_data_provider p ON p.id=own.provider_id
                    WHERE p.slug=%s AND own.is_safe AND NOT EXISTS (
                      SELECT 1 FROM football_externalmatchid api
                      WHERE api.provider='api_football' AND api.match_id=own.match_id
                    )
                """, (slug,))
                item["new_coverage_beyond_api_football"] = cursor.fetchone()[0]
                cursor.execute("""
                    SELECT avg(EXTRACT(EPOCH FROM (r.fetched_at-m.start_timestamp)))
                    FROM provider_data_providerrawsnapshot r
                    JOIN provider_data_provider p ON p.id=r.provider_id
                    JOIN provider_data_providermatchlink l ON l.provider_id=p.id AND l.external_match_id=r.external_match_id AND l.is_safe
                    JOIN football_match m ON m.id=l.match_id
                    WHERE p.slug=%s AND r.fetched_at >= %s
                """, (slug, now - timedelta(days=1)))
                latency = cursor.fetchone()[0]
                item["availability_relative_to_kickoff_seconds_24h_avg"] = float(latency) if latency is not None else None
                cursor.execute("""
                    SELECT request_count, success_count, error_count, started_at
                    FROM provider_data_providerfetchrun f JOIN provider_data_provider p ON p.id=f.provider_id
                    WHERE p.slug=%s ORDER BY f.started_at DESC LIMIT 1
                """, (slug,))
                latest = cursor.fetchone()
                item["latest_run"] = ({"requests": latest[0], "success": latest[1], "errors": latest[2], "started_at": latest[3]} if latest else None)
                result["providers"][slug] = item
            cursor.execute("SELECT count(*), max(fetched_at) FROM football_rawmatchdata WHERE provider='api_football'")
            legacy_raw, legacy_latest = cursor.fetchone()
            cursor.execute("SELECT count(*) FROM football_externalmatchid WHERE provider='api_football'")
            legacy_ids = cursor.fetchone()[0]
            result["providers"].setdefault("api_football", {}).update(
                legacy_raw_count=legacy_raw, legacy_latest_raw=legacy_latest,
                legacy_unique_external_match_ids=legacy_ids,
            )
            if "predictions_oddspapioddssnapshot" in tables:
                cursor.execute("SELECT count(*) FROM predictions_oddspapioddssnapshot")
                result["providers"].setdefault("oddspapi", {})["odds_snapshots"] = cursor.fetchone()[0]
        api_quota_path = production_root / "logs" / "api_football_quota.json"
        if api_quota_path.is_file():
            quota = json.loads(api_quota_path.read_text(encoding="utf-8"))
            used = quota.get("used") if isinstance(quota.get("used"), dict) else {}
            result["providers"].setdefault("api_football", {})["latest_run"] = {
                "requests": sum(int(value) for value in used.values()), "success": None,
                "errors": 0, "started_at": iso(now), "evidence": "same-day quota ledger",
                "quota_remaining": quota.get("remaining"),
            }
        beton_meta = list((production_root / "cache" / "beton_altenar" / "history").glob("**/*.meta.json"))
        if beton_meta:
            latest = max(beton_meta, key=lambda path: path.stat().st_mtime)
            value = json.loads(latest.read_text(encoding="utf-8"))
            captured = value.get("captured_at") or value.get("fetched_at")
            result["providers"].setdefault("beton_altenar", {})["latest_run"] = {
                "requests": int(value.get("request_count") or 1),
                "success": int(value.get("http_status") == 200),
                "errors": int(value.get("http_status") != 200), "started_at": captured,
                "event_count": value.get("event_count"), "market_count": value.get("market_count"),
            }
        atomic_json(target, result)
        return result
    except Exception as exc:
        result = {"available": False, "error": type(exc).__name__, "providers": {}}
        atomic_json(target, result)
        return result


def quality_report(output: Path, now: datetime, statuses: dict[str, Any], production: dict[str, Any] | None = None) -> dict[str, Any]:
    records = read_ledger(output / "audit" / "request_ledger.ndjson")
    production = production or {"available": False, "providers": {}}
    report: dict[str, Any] = {
        "date": now.date().isoformat(), "generated_at": iso(now),
        "production_evidence_available": production.get("available", False), "providers": {},
    }
    for provider in sorted(REQUIRED_PROVIDERS):
        rows = [row for row in records if row.get("provider") == provider and str(row.get("attempted_at", "")).startswith(now.date().isoformat())]
        ids = {value for row in rows for value in row.get("external_ids", [])}
        capabilities = Counter(row.get("capability") for row in rows if row.get("raw_usable"))
        quality = [row.get("quality") or {} for row in rows]
        useful_matches = sum(bool(item.get("usable")) for item in quality)
        prod = (production.get("providers") or {}).get(provider, {})
        prod_raw = int(prod.get("legacy_raw_count") or prod.get("raw_count") or prod.get("odds_snapshots") or 0)
        prod_ids = int(prod.get("legacy_unique_external_match_ids") or prod.get("unique_external_match_ids") or 0)
        latest_run = prod.get("latest_run") or {}
        latest_run_at = str(latest_run.get("started_at") or "")
        latest_today = latest_run if latest_run_at.startswith(now.date().isoformat()) else {}
        marginal = int(prod.get("new_coverage_beyond_api_football") or 0)
        report["providers"][provider] = {
            "collection_status": statuses[provider]["status"], "blocker": statuses[provider]["blocker"],
            "http_responses_today": len(rows) + int(latest_today.get("requests") or 0),
            "http_errors_today": sum(bool(row.get("error")) or not (200 <= int(row.get("http_status") or 0) < 300) for row in rows) + int(latest_today.get("errors") or 0),
            "production_latest_run": latest_run or None,
            "unique_external_match_ids": {"staging": len(ids), "production_evidence": prod_ids},
            "canonical_identity": {
                "matched": int(prod.get("matched") or 0), "ambiguous": int(prod.get("ambiguous") or 0),
                "independently_verified": int(prod.get("independently_verified") or 0),
                "staging_admissions": 0, "note": "staging never creates or verifies identity",
            },
            "usable": {
                "statistics": {"staging": sum(int(item.get("statistics_fields", 0) > 0) for item in quality), "production_normalized": int(prod.get("statistics") or 0)},
                "lineups": {"staging": sum(int(item.get("lineup_players", 0) > 0) for item in quality), "production_normalized": int(prod.get("lineups") or 0)},
                "events": {"staging": sum(int(item.get("events", 0) > 0) for item in quality), "production_normalized": int(prod.get("events") or 0)},
                "xg": {"staging": sum(bool(item.get("xg_present")) for item in quality), "production_normalized": int(prod.get("xg") or 0)},
                "raw_by_capability": dict(capabilities),
            },
            "new_coverage_beyond_api_football": marginal,
            "new_coverage_note": "production safe-link evidence only; staging RAW never contributes automatically",
            "availability_relative_to_kickoff_seconds": prod.get("availability_relative_to_kickoff_seconds_24h_avg"),
            "requests_per_new_usable_match": ((len(rows) + int(latest_today.get("requests") or 0)) / (useful_matches + marginal)) if useful_matches + marginal else None,
            "raw_responses": {"staging_today": sum(bool(row.get("raw_usable")) for row in rows), "production_total": prod_raw},
            "normalized_responses": sum(bool(row.get("normalized")) for row in rows),
            "production_admitted_responses": 0,
        }
    atomic_json(output / "quality" / f"{now.date().isoformat()}.json", report)
    atomic_json(output / "quality" / "latest.json", report)
    return report


def preflight(config: dict[str, Any], env: dict[str, str], output: Path, now: datetime) -> dict[str, Any]:
    timers = production_schedule_snapshot(config)
    statuses = provider_statuses(config, env, timers, now)
    result = {
        "generated_at": iso(now), "http_requests": 0, "production_writes": 0, "timer_changes": 0,
        "limits": config["campaign"], "providers": statuses, "production_timers": timers,
        "special_findings": {
            "jleague": "J1 excluded by frozen J2/J3 manifest and command choices; bounded J2/J3 history is available without broad discovery",
            "pfl": "official collector exposes current First/Second A/Second B calendar and standings endpoints without a season selector",
            "oddspapi": "legacy collector and 31 same-day artifacts found; RAW canary remains runtime-blocked until shared-ledger reconciliation confirms remaining and 00:00 UTC reset",
            "goal": "shared quota manager is mandatory; canary is capped at five total requests and production timer must remain inactive",
        },
    }
    atomic_json(output / "preflight.json", result)
    return result


def initialize_campaign(config: dict[str, Any], output: Path, now: datetime, accepted_by: str) -> dict[str, Any]:
    state_path = output / "state" / "campaign.json"
    if state_path.exists():
        return json.loads(state_path.read_text(encoding="utf-8"))
    duration = int(config["campaign"]["duration_hours"])
    state = {
        "schema_version": 1, "accepted_by": accepted_by, "initialized_at": iso(now),
        "deadline_utc": iso(now + timedelta(hours=duration)), "last_runs": {}, "completed": False,
    }
    atomic_json(state_path, state)
    append_json(output / "audit" / "campaign_events.ndjson", {"event": "initialized", **state})
    return state


def run_tick(args: argparse.Namespace, config: dict[str, Any], env: dict[str, str], output: Path, now: datetime) -> dict[str, Any]:
    state_path = output / "state" / "campaign.json"
    if not state_path.is_file():
        raise RuntimeError("campaign_not_initialized; run --initialize --accepted-by NAME first")
    state = json.loads(state_path.read_text(encoding="utf-8"))
    if now >= parse_time(state["deadline_utc"]):
        state["completed"] = True
        atomic_json(state_path, state)
        return {"status": "CAMPAIGN_COMPLETE", "requests": 0, "providers": {}}
    timers = production_schedule_snapshot(config)
    statuses = provider_statuses(config, env, timers, now)
    campaign = config["campaign"]
    started = time.monotonic()
    records = read_ledger(output / "audit" / "request_ledger.ndjson")
    used_requests = 0
    used_bytes = 0
    results: dict[str, Any] = {}
    free_bytes = shutil.disk_usage(output).free
    if free_bytes < int(campaign["minimum_free_bytes"]):
        raise RuntimeError("minimum_free_bytes_not_met")
    for provider, policy in config["providers"].items():
        status = statuses[provider]
        if status["status"] in {"BLOCKED", "REUSE_PRODUCTION"}:
            results[provider] = {"status": status["status"], "reason": status["blocker"], "requests": 0}
            continue
        last = state["last_runs"].get(provider)
        if last and (now - parse_time(last)).total_seconds() < int(policy["interval_seconds"]):
            results[provider] = {"status": "NOT_DUE", "requests": 0}
            continue
        if policy["mode"] == "goal_canary":
            result = goal_canary(
                policy, env=env, env_file=args.env_file, output=output,
                timeout=min(300, int(campaign["max_runtime_seconds"])), execute=args.execute,
            )
            results[provider] = result
            if args.execute:
                imported = merge_goal_ledger(output)
                result["merged_audit_records"] = imported
                used_requests += imported
                state["last_runs"][provider] = iso(now)
            continue
        if policy["mode"] == "oddspapi_canary":
            result = oddspapi_canary(
                policy, env=env, output=output,
                timeout=min(300, int(campaign["max_runtime_seconds"])), execute=args.execute,
            )
            results[provider] = result
            if args.execute:
                imported = merge_oddspapi_record(output)
                result["merged_audit_records"] = imported
                used_requests += imported
                state["last_runs"][provider] = iso(now)
            continue
        provider_daily = daily_attempts(records, provider, now)
        daily_left = int(policy["max_requests_per_utc_day"]) - provider_daily
        cycle_left = min(int(policy["max_requests_per_run"]), daily_left, int(campaign["max_requests_per_run"]) - used_requests)
        if cycle_left <= 0:
            results[provider] = {"status": "BUDGET_EXHAUSTED", "requests": 0}
            continue
        slot = int(now.timestamp()) // int(policy["interval_seconds"])
        specs = request_plan(policy["adapter"], slot=slot, production_root=args.production_root)[:cycle_left]
        existing = {row.get("request_fingerprint") for row in records}
        made = []
        for spec in specs:
            fingerprint = request_fingerprint(provider, spec["url"], slot)
            if fingerprint in existing:
                continue
            if not args.execute:
                made.append({"planned": True, "capability": spec["capability"]})
                continue
            bytes_left = min(int(policy["max_raw_bytes_per_run"]) - used_bytes, int(campaign["max_raw_bytes_per_run"]) - used_bytes)
            runtime_left = int(campaign["max_runtime_seconds"]) - (time.monotonic() - started)
            if bytes_left <= 0 or runtime_left <= 1:
                break
            record = execute_request(provider, spec, env=env, output=output, slot=slot, timeout=min(args.http_timeout, runtime_left), byte_limit=bytes_left)
            if provider == "jleague_official":
                record = normalize_jleague_record(record, output)
                atomic_json(output / (record["raw_path"] + ".meta.json"), record)
            append_json(output / "audit" / "request_ledger.ndjson", record)
            made.append(record)
            records.append(record)
            existing.add(fingerprint)
            used_requests += 1
            used_bytes += int(record["payload_size_bytes"])
        results[provider] = {"status": "EXECUTED" if args.execute else "PLANNED", "requests": len(made), "records": made}
        if args.execute or not specs:
            state["last_runs"][provider] = iso(now)
    atomic_json(state_path, state)
    production = production_quality_snapshot(env, output, now, args.production_root)
    quality = quality_report(output, now, statuses, production)
    cycle = {
        "started_at": iso(now), "finished_at": iso(utc_now()), "execute": args.execute,
        "requests": used_requests, "raw_bytes": used_bytes, "providers": results,
        "quality_report": str(output / "quality" / f"{now.date().isoformat()}.json"),
        "production_writes": 0, "timer_changes": 0,
    }
    append_json(output / "audit" / "cycle_ledger.ndjson", cycle)
    atomic_json(output / "latest_cycle.json", cycle)
    return cycle


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--env-file", type=Path, default=Path("/data/projects/football_predictor/.env"))
    parser.add_argument("--production-root", type=Path, default=Path("/data/projects/football_predictor"))
    parser.add_argument("--http-timeout", type=float, default=30.0)
    parser.add_argument("--preflight", action="store_true")
    parser.add_argument("--initialize", action="store_true")
    parser.add_argument("--accepted-by")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--now", help=argparse.SUPPRESS)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv or sys.argv[1:])
    if args.initialize and not args.accepted_by:
        raise SystemExit("--initialize requires --accepted-by")
    now = parse_time(args.now) if args.now else utc_now()
    config = load_config(args.config)
    env = load_env(args.env_file)
    output = args.output_root.resolve()
    output.mkdir(parents=True, exist_ok=True)
    lock_path = output / ".scheduler.lock"
    with lock_path.open("a+", encoding="utf-8") as lock_handle:
        try:
            fcntl.flock(lock_handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("another staging scheduler tick holds the lock")
        result: dict[str, Any] = {}
        if args.preflight:
            result["preflight"] = preflight(config, env, output, now)
        if args.initialize:
            result["campaign"] = initialize_campaign(config, output, now, args.accepted_by)
        if not args.preflight and not args.initialize:
            result = run_tick(args, config, env, output, now)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
