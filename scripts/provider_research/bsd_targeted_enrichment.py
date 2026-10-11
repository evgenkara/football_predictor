#!/usr/bin/env python3
"""Independent RAW-only BSD enrichment; planning is the default mode.

HTTP requires --execute, --http-approved, a current total-account quota
confirmation, and an atomic reservation in the running staging campaign's
shared ledger. Missing evidence fails closed before transport construction.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

COLLECTOR_VERSION = "bsd_targeted_enrichment_v1"
MANIFEST_VERSION = "bsd_target_manifest_v1"
NORMALIZATION_VERSION = "bsd_target_normalization_v1"
BASE_URL = "https://sports.bzzoiro.com/api/v2"
CAPABILITIES = {
    "statistics": ("team_match_stats", "/events/{event_id}/stats/"),
    "lineups": ("lineups", "/events/{event_id}/lineups/"),
    "player_stats": ("player_match_stats", "/events/{event_id}/player-stats/"),
    "events": ("events", "/events/{event_id}/incidents/"),
}
GAP_KEYS = {"statistics", "xg", "lineups", "events"}
SAFE_HEADERS = {
    "content-type", "content-length", "date", "etag", "last-modified",
    "retry-after", "ratelimit", "ratelimit-policy", "x-ratelimit-limit",
    "x-ratelimit-remaining", "x-ratelimit-reset",
}


class SafetyError(RuntimeError):
    pass


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def parse_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timestamp must include a timezone")
    return parsed.astimezone(timezone.utc)


def iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def canonical_bytes(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        default=str,
    ).encode("utf-8")


def sha256(value: Any) -> str:
    return hashlib.sha256(
        value if isinstance(value, bytes) else canonical_bytes(value)
    ).hexdigest()


def atomic_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_bytes(canonical_bytes(value) + b"\n")
    os.replace(temporary, path)


def append_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(canonical_bytes(value).decode() + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def read_ledger(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    result = []
    for line_number, line in enumerate(
        path.read_text(encoding="utf-8").splitlines(), 1
    ):
        if not line.strip():
            continue
        try:
            result.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise SafetyError(
                f"invalid ledger JSON at line {line_number}"
            ) from exc
    return result


def sanitized_headers(headers: Any) -> dict[str, str]:
    return {
        str(key).lower(): str(value)
        for key, value in (headers.items() if headers else [])
        if str(key).lower() in SAFE_HEADERS
    }


def contains_secret(value: Any, secrets: list[str]) -> bool:
    encoded = canonical_bytes(value).decode(errors="replace")
    lowered = encoded.casefold()
    return (
        any(secret and secret in encoded for secret in secrets)
        or any(marker in lowered for marker in (
            'authorization"', 'api_key"', 'api-key"', 'x-api-key"', "token ",
        ))
    )


def validate_candidate(row: dict[str, Any], *, now: datetime) -> dict[str, Any]:
    required = (
        "canonical_match_id", "bsd_event_id", "api_football_fixture_id",
        "kickoff_utc", "home_team", "away_team", "identity",
        "api_football_gaps", "bsd_evidence",
    )
    missing = [key for key in required if key not in row]
    if missing:
        raise SafetyError(f"candidate missing fields: {missing}")
    if not str(row["canonical_match_id"]).isdigit():
        raise SafetyError("canonical_match_id must be numeric")
    if not str(row["bsd_event_id"]).isdigit():
        raise SafetyError("bsd_event_id must be numeric")
    if not str(row["api_football_fixture_id"]).strip():
        raise SafetyError("api_football_fixture_id is required")
    identity = row["identity"]
    if identity.get("is_safe") is not True:
        raise SafetyError("unsafe BSD identity")
    if not identity.get("identity_version") or not identity.get("provenance"):
        raise SafetyError("identity version and provenance are required")
    if parse_time(row["kickoff_utc"]) > now - timedelta(hours=2):
        raise SafetyError("candidate is not demonstrably post-match")
    gaps = row["api_football_gaps"]
    if set(gaps) != GAP_KEYS or any(
        not isinstance(value, bool) for value in gaps.values()
    ):
        raise SafetyError("four explicit boolean API-Football gaps required")
    if not any(gaps.values()):
        raise SafetyError("candidate has no API-Football gap")
    if set(row["bsd_evidence"]) != set(CAPABILITIES):
        raise SafetyError("every BSD endpoint needs explicit evaluation")
    return row


def freeze_manifest(source: dict[str, Any], *, now: datetime) -> dict[str, Any]:
    candidates = [
        validate_candidate(dict(row), now=now)
        for row in source.get("candidates", [])
    ]
    if not candidates:
        raise SafetyError("no eligible candidates")
    canonical_ids = [str(row["canonical_match_id"]) for row in candidates]
    bsd_ids = [str(row["bsd_event_id"]) for row in candidates]
    if len(set(canonical_ids)) != len(canonical_ids):
        raise SafetyError("duplicate canonical match id")
    if len(set(bsd_ids)) != len(bsd_ids):
        raise SafetyError("duplicate BSD event id")
    candidates.sort(key=lambda row: (
        -sum(row["api_football_gaps"].values()),
        row["kickoff_utc"], str(row["canonical_match_id"]),
    ))
    manifest = {
        "schema_version": 1, "manifest_version": MANIFEST_VERSION,
        "provider": "bsd_football", "phase": "postmatch",
        "causal_use": "postmatch_truth_only_not_prematch_features",
        "generated_at": iso(now), "source": source.get("source") or {},
        "candidates": candidates,
    }
    manifest["manifest_sha256"] = sha256(manifest)
    return manifest


def verify_manifest(manifest: dict[str, Any], *, now: datetime) -> None:
    unsigned = dict(manifest)
    expected = unsigned.pop("manifest_sha256", "")
    if not expected or sha256(unsigned) != expected:
        raise SafetyError("candidate manifest digest mismatch")
    if manifest.get("manifest_version") != MANIFEST_VERSION:
        raise SafetyError("unsupported candidate manifest")
    for row in manifest.get("candidates") or []:
        validate_candidate(row, now=now)


def _concrete(value: Any) -> bool:
    if value is None or isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return True
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, list):
        return any(_concrete(item) for item in value)
    if isinstance(value, dict):
        return any(
            _concrete(item) for key, item in value.items()
            if key not in {"estimated", "xg_estimated"}
        )
    return False


def _rows(payload: Any, keys: tuple[str, ...]) -> list[Any]:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in keys:
            if isinstance(payload.get(key), list):
                return payload[key]
    return []


def _actual_number(value: Any) -> bool:
    if isinstance(value, bool) or value is None:
        return False
    if isinstance(value, (int, float)):
        return True
    if isinstance(value, str):
        try:
            float(value.strip().rstrip("%"))
            return True
        except (TypeError, ValueError):
            return False
    return False


def evaluate_payload(
    capability: str, payload: Any, http_status: int | None = 200
) -> dict[str, Any]:
    result = {
        "semantic_status": "error", "useful": False, "item_count": 0,
        "normalization_version": NORMALIZATION_VERSION,
        "quality": {}, "xg_present": False,
    }
    if http_status == 429:
        return {**result, "semantic_status": "rate_limited"}
    if http_status == 403:
        return {**result, "semantic_status": "forbidden"}
    if http_status is None or not 200 <= http_status < 300:
        return result
    if capability == "statistics":
        stats = payload.get("stats") if isinstance(payload, dict) else None
        extras = [
            payload.get(key) for key in (
                "shotmap", "momentum", "average_positions", "xg_per_minute",
            )
        ] if isinstance(payload, dict) else []
        useful = _concrete(stats) or any(_concrete(item) for item in extras)
        home = stats.get("home", {}) if isinstance(stats, dict) else {}
        away = stats.get("away", {}) if isinstance(stats, dict) else {}
        xg_keys = ("xg", "expected_goals")
        xg = (
            any(_actual_number(home.get(key)) for key in xg_keys)
            and any(_actual_number(away.get(key)) for key in xg_keys)
        )
        pairs = sum(
            home.get(key) is not None and away.get(key) is not None
            for key in set(home) | set(away)
            if key not in {"estimated", "xg_estimated"}
        )
        return {
            **result, "semantic_status": "success" if useful else "empty",
            "useful": useful, "item_count": pairs, "xg_present": xg,
            "quality": {
                "paired_stat_fields": pairs, "actual_source_xg_pair": xg,
            },
        }
    if capability == "lineups":
        blocks = payload.get("lineups") if isinstance(payload, dict) else None
        counts = {}
        for side in ("home", "away"):
            block = blocks.get(side, {}) if isinstance(blocks, dict) else {}
            counts[side] = sum(
                len(block.get(key) or []) for key in ("players", "substitutes")
            )
        useful = sum(counts.values()) > 0
        complete = counts.get("home", 0) >= 11 and counts.get("away", 0) >= 11
        return {
            **result,
            "semantic_status": (
                "success" if complete else "partial" if useful else "empty"
            ),
            "useful": useful, "item_count": sum(counts.values()),
            "quality": {
                "players_by_side": counts, "complete_both_sides": complete,
            },
        }
    if capability == "player_stats":
        rows = _rows(payload, ("player_stats", "results", "stats"))
        count = sum(isinstance(row, dict) and _concrete(row) for row in rows)
        return {
            **result, "semantic_status": "success" if count else "empty",
            "useful": bool(count), "item_count": count,
            "quality": {"concrete_player_rows": count},
        }
    if capability == "events":
        rows = _rows(payload, ("incidents", "events", "results"))
        accepted = sum(
            isinstance(row, dict) and bool(row.get("type")) for row in rows
        )
        return {
            **result, "semantic_status": "success" if accepted else "empty",
            "useful": bool(accepted), "item_count": accepted,
            "quality": {
                "accepted_events": accepted,
                "rejected_events": len(rows) - accepted,
            },
        }
    raise SafetyError(f"unknown capability: {capability}")


def capability_would_increment(
    candidate: dict[str, Any], capability: str, evaluation: dict[str, Any]
) -> bool:
    if not evaluation.get("useful"):
        return False
    gaps = candidate["api_football_gaps"]
    if capability == "statistics":
        return bool(
            gaps["statistics"]
            or (gaps["xg"] and evaluation.get("xg_present"))
        )
    if capability in {"lineups", "events"}:
        return gaps[capability]
    return bool(candidate.get("api_football_player_stats_gap"))


def request_id(candidate: dict[str, Any], capability: str) -> str:
    return sha256([
        COLLECTOR_VERSION, candidate["canonical_match_id"],
        candidate["bsd_event_id"], capability,
    ])


def build_plan(
    manifest: dict[str, Any], completed: set[str]
) -> dict[str, Any]:
    queued, reused = [], []
    for candidate in manifest["candidates"]:
        gaps = candidate["api_football_gaps"]
        targets = {
            "statistics": gaps["statistics"] or gaps["xg"],
            "lineups": gaps["lineups"], "events": gaps["events"],
            "player_stats": bool(candidate.get("api_football_player_stats_gap")),
        }
        for capability in ("statistics", "lineups", "player_stats", "events"):
            evidence = candidate["bsd_evidence"][capability]
            rid = request_id(candidate, capability)
            base = {
                "request_id": rid,
                "canonical_match_id": candidate["canonical_match_id"],
                "bsd_event_id": candidate["bsd_event_id"],
                "capability": capability,
                "source_event_time": candidate["kickoff_utc"],
                "identity_version": candidate["identity"]["identity_version"],
                "identity_provenance_sha256": sha256(
                    candidate["identity"]["provenance"]
                ),
                "api_football_gaps": candidate["api_football_gaps"],
            }
            if evidence.get("available"):
                reused.append({
                    **base,
                    "usefulness": (
                        "incremental" if evidence.get("incremental")
                        else "non_incremental"
                    ),
                    "evidence": evidence,
                })
            elif targets[capability] and rid not in completed:
                queued.append({
                    **base,
                    "endpoint": CAPABILITIES[capability][1].format(
                        event_id=candidate["bsd_event_id"]
                    ),
                    "expected_usefulness": (
                        "fill_actual_xg_or_team_statistics"
                        if capability == "statistics"
                        else "fill_player_statistics"
                        if capability == "player_stats"
                        else f"fill_{capability}"
                    ),
                })
    return {"offline_reuse": reused, "http_queue": queued}


class SharedQuotaGuard:
    def __init__(
        self, root: Path, confirmation: Path, *, now: datetime
    ):
        self.root = root.resolve()
        self.confirmation_path = confirmation.resolve()
        self.now = now
        self.lock_path = self.root / ".scheduler.lock"
        self.shared_ledger = self.root / "audit" / "request_ledger.ndjson"

    def inspect(self) -> dict[str, Any]:
        if (
            not self.root.is_dir() or not self.lock_path.exists()
            or not self.shared_ledger.exists()
        ):
            raise SafetyError("shared_campaign_state_unavailable")
        if not self.confirmation_path.is_file():
            raise SafetyError("total_account_quota_unconfirmed")
        confirmation = read_json(self.confirmation_path)
        today = self.now.date().isoformat()
        if (
            confirmation.get("provider") != "bsd_football"
            or confirmation.get("utc_date") != today
            or confirmation.get("staging_daily_allowance") != 4
        ):
            raise SafetyError("quota_confirmation_scope_mismatch")
        if confirmation.get("cross_process_ledger") != str(
            self.shared_ledger
        ):
            raise SafetyError("quota_confirmation_ledger_mismatch")
        if int(confirmation.get("account_limit") or 0) <= 0:
            raise SafetyError("total_account_quota_unknown")
        if int(confirmation.get("confirmed_remaining") or 0) < 1:
            raise SafetyError("account_quota_exhausted")
        if parse_time(
            confirmation.get("expires_at", "1970-01-01T00:00:00Z")
        ) <= self.now:
            raise SafetyError("quota_confirmation_expired")
        if set(confirmation.get("coordinated_producers") or []) != {
            "autonomous_provider_staging_v1", COLLECTOR_VERSION,
        }:
            raise SafetyError("cross_process_producers_unconfirmed")
        attempts = sum(
            row.get("provider") == "bsd_football"
            and str(row.get("attempted_at", "")).startswith(today)
            for row in read_ledger(self.shared_ledger)
        )
        if attempts >= 4:
            raise SafetyError("shared_staging_daily_allowance_exhausted")
        return {
            "confirmation": confirmation, "attempts": attempts,
            "remaining_staging": 4 - attempts,
        }

    def reserve(
        self, task: dict[str, Any]
    ) -> tuple[Any, dict[str, Any]]:
        handle = self.lock_path.open("a+", encoding="utf-8")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            handle.close()
            raise SafetyError("shared_campaign_collector_active") from exc
        try:
            state = self.inspect()
            records = read_ledger(self.shared_ledger)
            if any(
                row.get("request_fingerprint") == task["request_id"]
                for row in records
            ):
                raise SafetyError("duplicate_shared_reservation")
            reservation = {
                "provider": "bsd_football", "attempted_at": iso(self.now),
                "request_fingerprint": task["request_id"],
                "capability": task["capability"],
                "external_match_id": task["bsd_event_id"],
                "payload_size_bytes": 0, "reservation_only": True,
                "reservation_owner": COLLECTOR_VERSION,
                "account_quota_remaining_before": (
                    state["confirmation"]["confirmed_remaining"]
                ),
                "shared_staging_remaining_before": state["remaining_staging"],
            }
            append_json(self.shared_ledger, reservation)
            return handle, reservation
        except Exception:
            handle.close()
            raise


def default_transport(
    endpoint: str, api_key: str, timeout: float
) -> tuple[int | None, bytes, dict[str, str], str]:
    request = Request(
        BASE_URL + endpoint,
        headers={
            "Authorization": "Token " + api_key,
            "Accept": "application/json",
            "User-Agent": "Magicscore-BSD-Targeted/1.0",
        },
        method="GET",
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            return (
                int(response.status), response.read(),
                sanitized_headers(response.headers), "",
            )
    except HTTPError as exc:
        return (
            int(exc.code), exc.read(), sanitized_headers(exc.headers),
            f"HTTP_{exc.code}",
        )
    except (URLError, TimeoutError, OSError) as exc:
        return None, b"", {}, type(exc).__name__


def execute_one(
    task: dict[str, Any], *, output: Path, api_key: str,
    guard: SharedQuotaGuard, now: datetime,
    transport: Callable[
        [str, str, float], tuple[int | None, bytes, dict[str, str], str]
    ] = default_transport,
    timeout: float = 30.0,
) -> dict[str, Any]:
    lock_handle, reservation = guard.reserve(task)
    requested_at = utc_now()
    try:
        status, raw, headers, error = transport(
            task["endpoint"], api_key, timeout
        )
        headers = sanitized_headers(headers)
        received_at = utc_now()
        digest = sha256(raw)
        raw_rel = (
            Path("raw") / task["capability"] / str(task["bsd_event_id"])
            / f"{task['request_id'][:16]}_{digest[:16]}.json"
        )
        raw_path = output / raw_rel
        raw_path.parent.mkdir(parents=True, exist_ok=True)
        if raw_path.exists() and raw_path.read_bytes() != raw:
            raise SafetyError("append_only_raw_collision")
        if not raw_path.exists():
            descriptor = os.open(
                raw_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
            )
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(raw)
                handle.flush()
                os.fsync(handle.fileno())
        payload, decode_error = None, ""
        if raw:
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                decode_error = "invalid_json"
        evaluation = evaluate_payload(task["capability"], payload, status)
        record = {
            **task, "collector_version": COLLECTOR_VERSION,
            "requested_at": iso(requested_at), "received_at": iso(received_at),
            "phase": "postmatch",
            "causal_use": "postmatch_truth_only_not_prematch_features",
            "http_status": status,
            "semantic_status": evaluation["semantic_status"],
            "response_headers": headers, "error": error or decode_error,
            "payload_size_bytes": len(raw), "content_sha256": digest,
            "raw_path": str(raw_rel), "normalization": evaluation,
            "quota_reservation": reservation,
        }
        if contains_secret(record, [api_key]):
            raise SafetyError("credential_leak_detected")
        meta_path = raw_path.with_suffix(raw_path.suffix + ".meta.json")
        if meta_path.exists() and read_json(meta_path) != record:
            raise SafetyError("append_only_metadata_collision")
        if not meta_path.exists():
            descriptor = os.open(
                meta_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
            )
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(canonical_bytes(record) + b"\n")
                handle.flush()
                os.fsync(handle.fileno())
        append_json(output / "audit" / "response_ledger.ndjson", record)
        return record
    finally:
        lock_handle.close()


def recovery_completed(output: Path) -> set[str]:
    completed = {
        str(row["request_id"])
        for row in read_ledger(output / "audit" / "response_ledger.ndjson")
        if row.get("request_id")
    }
    paths = (
        (output / "raw").glob("**/*.meta.json")
        if (output / "raw").is_dir() else ()
    )
    for path in paths:
        row = read_json(path)
        if row.get("request_id"):
            completed.add(str(row["request_id"]))
    return completed


def report(
    manifest: dict[str, Any], plan: dict[str, Any], *,
    now: datetime, quota: dict[str, Any],
) -> dict[str, Any]:
    candidates = {
        str(row["canonical_match_id"]): row for row in manifest["candidates"]
    }
    seen = {
        key: set() for key in (
            "statistics", "xg", "lineups", "events", "player_stats",
        )
    }
    for row in plan["offline_reuse"]:
        if row["usefulness"] != "incremental":
            continue
        capability = row["capability"]
        match_id = str(row["canonical_match_id"])
        seen[capability].add(match_id)
        if (
            capability == "statistics"
            and row["evidence"].get("xg_present")
            and candidates[match_id]["api_football_gaps"]["xg"]
        ):
            seen["xg"].add(match_id)
    return {
        "schema_version": 1, "generated_at": iso(now), "mode": "dry_run",
        "http_requests": 0, "database_writes": 0,
        "product_table_writes": 0,
        "manifest_sha256": manifest["manifest_sha256"],
        "candidate_matches": len(manifest["candidates"]),
        "offline_responses_reused": len(plan["offline_reuse"]),
        "http_tasks_remaining": len(plan["http_queue"]),
        "real_incremental_offline_evidence_against_api_football": {
            key: len(value) for key, value in seen.items()
        },
        "causality": {
            "classification": "postmatch_truth",
            "prematch_feature_eligible": False,
            "reason": (
                "BSD detail endpoints are evaluated after settled match kickoff"
            ),
        },
        "quota_gate": quota,
        "activation": (
            "not_approved; --execute and --http-approved are both required"
        ),
    }


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument(
        "--shared-state-root", type=Path,
        default=Path("/data/staging/magicscore_provider_autonomous_v1"),
    )
    parser.add_argument("--quota-confirmation", type=Path)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--http-approved", action="store_true")
    parser.add_argument("--http-timeout", type=float, default=30.0)
    parser.add_argument("--now", help=argparse.SUPPRESS)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv or sys.argv[1:])
    now = parse_time(args.now) if args.now else utc_now()
    output = args.output_root.resolve()
    output.mkdir(parents=True, exist_ok=True)
    manifest_path = (
        args.manifest or output / "candidate_manifest.json"
    ).resolve()
    if args.source:
        frozen = freeze_manifest(read_json(args.source), now=now)
        if manifest_path.exists() and read_json(manifest_path) != frozen:
            raise SafetyError("immutable candidate manifest already exists")
        if not manifest_path.exists():
            atomic_json(manifest_path, frozen)
    if not manifest_path.is_file():
        raise SafetyError("candidate manifest is required")
    manifest = read_json(manifest_path)
    verify_manifest(manifest, now=now)
    plan = build_plan(manifest, recovery_completed(output))
    atomic_json(output / "planning" / "request_plan.json", plan)
    if args.quota_confirmation is None:
        quota = {
            "status": "BLOCKED",
            "reason": "total_account_quota_unconfirmed",
        }
    else:
        try:
            state = SharedQuotaGuard(
                args.shared_state_root, args.quota_confirmation, now=now
            ).inspect()
            quota = {
                "status": "READY",
                "shared_attempts_today": state["attempts"],
                "shared_staging_remaining": state["remaining_staging"],
                "account_remaining_confirmed": (
                    state["confirmation"]["confirmed_remaining"]
                ),
            }
        except SafetyError as exc:
            quota = {"status": "BLOCKED", "reason": str(exc)}
    dry_report = report(manifest, plan, now=now, quota=quota)
    atomic_json(output / "planning" / "dry_run_report.json", dry_report)
    if not args.execute:
        print(json.dumps(dry_report, sort_keys=True))
        return 0
    if not args.http_approved:
        raise SafetyError("explicit_http_approval_missing")
    if quota.get("status") != "READY" or args.quota_confirmation is None:
        raise SafetyError(str(quota.get("reason") or "quota_gate_closed"))
    if not plan["http_queue"]:
        print(json.dumps({"status": "COMPLETE", "requests": 0}))
        return 0
    api_key = os.environ.get("BSD_API_KEY", "").strip()
    if not api_key:
        raise SafetyError("BSD_API_KEY_missing")
    record = execute_one(
        plan["http_queue"][0], output=output, api_key=api_key,
        guard=SharedQuotaGuard(
            args.shared_state_root, args.quota_confirmation, now=now
        ),
        now=now, timeout=args.http_timeout,
    )
    atomic_json(output / "state" / "checkpoint.json", {
        "updated_at": iso(utc_now()),
        "last_request_id": record["request_id"],
        "completed_request_ids": sorted(recovery_completed(output)),
    })
    print(json.dumps({
        "status": "EXECUTED", "requests": 1, "record": record,
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SafetyError as exc:
        print(json.dumps({
            "status": "BLOCKED", "reason": str(exc), "http_requests": 0,
        }), file=sys.stderr)
        raise SystemExit(2)
