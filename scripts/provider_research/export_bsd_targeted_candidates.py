#!/usr/bin/env python3
"""Read-only PostgreSQL exporter for BSD targeted-enrichment candidates.

This script sets PostgreSQL's default transaction to read-only and emits only
compact identity, gap and response-quality evidence. With --raw-output-root it
copies existing payloads into an independent append-only filesystem store. It
never mutates database state.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.provider_research.bsd_targeted_enrichment import (
    CAPABILITIES,
    COLLECTOR_VERSION,
    append_json,
    atomic_json,
    canonical_bytes,
    capability_would_increment,
    evaluate_payload,
    iso,
    sanitized_headers,
    sha256,
)


SQL = """
WITH base AS (
  SELECT
    l.id AS link_id,
    l.match_id AS canonical_match_id,
    l.external_match_id AS bsd_event_id,
    api.external_id AS api_football_fixture_id,
    m.start_timestamp,
    home.name AS home_team,
    away.name AS away_team,
    tournament.name AS tournament,
    l.external_tournament_id AS bsd_tournament_id,
    l.is_verified,
    l.resolution_method,
    l.confidence,
    l.direct_score,
    l.reverse_score,
    l.margin,
    l.kickoff_delta_seconds,
    l.evidence,
    COALESCE(stats.normalization_status <> 'success', TRUE) AS statistics_gap,
    NOT EXISTS (
      SELECT 1 FROM football_matchstatistics normalized
      WHERE normalized.match_id = l.match_id
        AND normalized.provider = 'api_football'
        AND normalized.home_xg IS NOT NULL
        AND normalized.away_xg IS NOT NULL
    ) AS xg_gap,
    COALESCE((lineups.data->>'results')::integer = 0, TRUE) AS lineups_gap,
    COALESCE((events.data->>'results')::integer = 0, TRUE) AS events_gap,
    COALESCE((players.data->>'results')::integer = 0, TRUE) AS players_gap,
    EXISTS (
      SELECT 1
      FROM provider_data_providerrawsnapshot existing
      WHERE existing.provider_id = provider.id
        AND existing.external_match_id = l.external_match_id
        AND existing.capability IN (
          'team_match_stats', 'lineups', 'player_match_stats', 'events'
        )
    ) AS has_bsd_evidence
  FROM provider_data_providermatchlink l
  JOIN provider_data_provider provider
    ON provider.id = l.provider_id AND provider.slug = 'bsd_football'
  JOIN football_match m ON m.id = l.match_id
  JOIN football_team home ON home.id = m.home_team_id
  JOIN football_team away ON away.id = m.away_team_id
  JOIN football_tournament tournament ON tournament.id = m.tournament_id
  JOIN football_externalmatchid api
    ON api.match_id = l.match_id AND api.provider = 'api_football'
  LEFT JOIN football_rawmatchdata stats
    ON stats.match_id = l.match_id
   AND stats.provider = 'api_football' AND stats.data_type = 'statistics'
  LEFT JOIN football_rawmatchdata lineups
    ON lineups.match_id = l.match_id
   AND lineups.provider = 'api_football' AND lineups.data_type = 'lineups'
  LEFT JOIN football_rawmatchdata events
    ON events.match_id = l.match_id
   AND events.provider = 'api_football' AND events.data_type = 'event'
  LEFT JOIN football_rawmatchdata players
    ON players.match_id = l.match_id
   AND players.provider = 'api_football' AND players.data_type = 'players'
  WHERE l.is_safe
    AND NOT EXISTS (
      SELECT 1
      FROM provider_data_providermatchlink ambiguous
      WHERE ambiguous.provider_id = l.provider_id
        AND ambiguous.external_match_id = l.external_match_id
        AND ambiguous.id <> l.id
    )
    AND NOT EXISTS (
      SELECT 1
      FROM provider_data_providermatchlink duplicate_match
      WHERE duplicate_match.provider_id = l.provider_id
        AND duplicate_match.match_id = l.match_id
        AND duplicate_match.id <> l.id
    )
    AND l.source_home_score IS NOT NULL
    AND l.source_away_score IS NOT NULL
    AND m.start_timestamp <= %(settled_before)s
    AND (
      COALESCE(stats.normalization_status <> 'success', TRUE)
      OR NOT EXISTS (
        SELECT 1 FROM football_matchstatistics normalized
        WHERE normalized.match_id = l.match_id
          AND normalized.provider = 'api_football'
          AND normalized.home_xg IS NOT NULL
          AND normalized.away_xg IS NOT NULL
      )
      OR COALESCE((lineups.data->>'results')::integer = 0, TRUE)
      OR COALESCE((events.data->>'results')::integer = 0, TRUE)
    )
  ORDER BY
    has_bsd_evidence DESC,
    (
      COALESCE(stats.normalization_status <> 'success', TRUE)::integer
      + (NOT EXISTS (
          SELECT 1 FROM football_matchstatistics normalized
          WHERE normalized.match_id = l.match_id
            AND normalized.provider = 'api_football'
            AND normalized.home_xg IS NOT NULL
            AND normalized.away_xg IS NOT NULL
        ))::integer
      + COALESCE((lineups.data->>'results')::integer = 0, TRUE)::integer
      + COALESCE((events.data->>'results')::integer = 0, TRUE)::integer
    ) DESC,
    m.start_timestamp DESC,
    l.match_id
  LIMIT %(scan_limit)s
)
SELECT
  base.*,
  snapshot.id AS snapshot_id,
  snapshot.capability,
  snapshot.fetched_at,
  snapshot.http_status,
  snapshot.semantic_status,
  snapshot.response_headers,
  snapshot.content_sha256,
  snapshot.payload_size_bytes,
  snapshot.collector_version,
  snapshot.schema_version,
  snapshot.payload
FROM base
LEFT JOIN LATERAL (
  SELECT DISTINCT ON (raw.capability)
    raw.id, raw.capability, raw.fetched_at, raw.http_status,
    raw.semantic_status, raw.response_headers,
    raw.content_sha256, raw.payload_size_bytes,
    raw.collector_version, raw.schema_version, raw.payload
  FROM provider_data_providerrawsnapshot raw
  JOIN provider_data_provider provider ON provider.id = raw.provider_id
  WHERE provider.slug = 'bsd_football'
    AND raw.external_match_id = base.bsd_event_id
    AND raw.capability IN (
      'team_match_stats', 'lineups', 'player_match_stats', 'events'
    )
  ORDER BY raw.capability, raw.fetched_at DESC, raw.id DESC
) snapshot ON TRUE
ORDER BY
  base.has_bsd_evidence DESC,
  base.start_timestamp DESC,
  base.canonical_match_id,
  snapshot.capability
"""

CAPABILITY_BY_DB = {
    contract: name for name, (contract, _endpoint) in CAPABILITIES.items()
}


def load_env(path: Path) -> dict[str, str]:
    result = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) > 1 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        result[key.removeprefix("export ").strip()] = value
    return result


def export_candidates(
    connection, *, as_of: datetime, scan_limit: int, limit: int,
    raw_output: Path | None = None,
) -> dict:
    cursor = connection.cursor()
    cursor.execute("SHOW transaction_read_only")
    if cursor.fetchone()[0] != "on":
        raise RuntimeError("database session is not read-only")
    cursor.execute(SQL, {
        "settled_before": as_of - timedelta(hours=2),
        "scan_limit": scan_limit,
    })
    columns = [item.name for item in cursor.description]
    grouped = {}
    for values in cursor.fetchall():
        row = dict(zip(columns, values))
        match_id = str(row["canonical_match_id"])
        candidate = grouped.setdefault(match_id, {
            "canonical_match_id": row["canonical_match_id"],
            "bsd_event_id": str(row["bsd_event_id"]),
            "api_football_fixture_id": str(row["api_football_fixture_id"]),
            "kickoff_utc": iso(row["start_timestamp"]),
            "home_team": row["home_team"],
            "away_team": row["away_team"],
            "tournament": row["tournament"],
            "bsd_tournament_id": str(row["bsd_tournament_id"] or ""),
            "identity": {
                "is_safe": True,
                "is_verified": bool(row["is_verified"]),
                "identity_version": (
                    (row["evidence"] or {}).get("identity_version")
                    or "unknown"
                ),
                "provenance": {
                    "provider_match_link_id": row["link_id"],
                    "resolution_method": row["resolution_method"],
                    "confidence": row["confidence"],
                    "direct_score": row["direct_score"],
                    "reverse_score": row["reverse_score"],
                    "margin": row["margin"],
                    "kickoff_delta_seconds": row["kickoff_delta_seconds"],
                    "resolver_evidence": row["evidence"] or {},
                },
            },
            "api_football_gaps": {
                "statistics": bool(row["statistics_gap"]),
                "xg": bool(row["xg_gap"]),
                "lineups": bool(row["lineups_gap"]),
                "events": bool(row["events_gap"]),
            },
            "api_football_player_stats_gap": bool(row["players_gap"]),
            "bsd_evidence": {
                name: {
                    "available": False, "incremental": False,
                    "reason": "no_existing_response",
                }
                for name in CAPABILITIES
            },
        })
        if row["snapshot_id"] is None:
            continue
        capability = CAPABILITY_BY_DB[row["capability"]]
        evaluation = evaluate_payload(
            capability, row["payload"], row["http_status"]
        )
        independent_raw_path = ""
        if raw_output is not None:
            payload_bytes = canonical_bytes(row["payload"])
            payload_sha256 = sha256(payload_bytes)
            raw_rel = (
                Path("raw") / "offline_reuse" / capability
                / str(row["bsd_event_id"])
                / f"{row['snapshot_id']}_{payload_sha256[:16]}.json"
            )
            raw_path = raw_output / raw_rel
            raw_path.parent.mkdir(parents=True, exist_ok=True)
            created = False
            if raw_path.exists():
                if raw_path.read_bytes() != payload_bytes:
                    raise RuntimeError("append-only offline RAW collision")
            else:
                descriptor = os.open(
                    raw_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
                )
                with os.fdopen(descriptor, "wb") as handle:
                    handle.write(payload_bytes)
                    handle.flush()
                    os.fsync(handle.fileno())
                created = True
            metadata = {
                "collector_version": COLLECTOR_VERSION,
                "collection_mode": "offline_reuse",
                "copied_at": iso(as_of),
                "original_snapshot_id": row["snapshot_id"],
                "provider": "bsd_football",
                "canonical_match_id": row["canonical_match_id"],
                "external_match_id": str(row["bsd_event_id"]),
                "capability": capability,
                "source_event_time": iso(row["start_timestamp"]),
                "source_fetched_at": iso(row["fetched_at"]),
                "http_status": row["http_status"],
                "semantic_status": evaluation["semantic_status"],
                "response_headers": sanitized_headers(
                    row["response_headers"]
                ),
                "content_sha256": payload_sha256,
                "original_content_sha256": row["content_sha256"],
                "payload_size_bytes": len(payload_bytes),
                "identity_version": candidate["identity"]["identity_version"],
                "identity_provenance_sha256": sha256(
                    candidate["identity"]["provenance"]
                ),
                "normalization": evaluation,
                "phase": "postmatch",
                "causal_use": "postmatch_truth_only_not_prematch_features",
                "raw_path": str(raw_rel),
            }
            meta_path = raw_path.with_suffix(".json.meta.json")
            if meta_path.exists():
                existing_metadata = json.loads(meta_path.read_text())
                immutable_keys = (
                    "original_snapshot_id", "external_match_id", "capability",
                    "content_sha256", "payload_size_bytes", "raw_path",
                )
                if any(
                    existing_metadata.get(key) != metadata.get(key)
                    for key in immutable_keys
                ):
                    raise RuntimeError("append-only offline metadata collision")
            else:
                descriptor = os.open(
                    meta_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
                )
                with os.fdopen(descriptor, "wb") as handle:
                    handle.write(canonical_bytes(metadata) + b"\n")
                    handle.flush()
                    os.fsync(handle.fileno())
            if created:
                append_json(
                    raw_output / "audit" / "offline_reuse_ledger.ndjson",
                    metadata,
                )
            independent_raw_path = str(raw_rel)
        candidate["bsd_evidence"][capability] = {
            "available": True,
            "snapshot_id": row["snapshot_id"],
            "fetched_at": iso(row["fetched_at"]),
            "http_status": row["http_status"],
            "semantic_status": evaluation["semantic_status"],
            "item_count": evaluation["item_count"],
            "normalization_quality": evaluation["quality"],
            "normalization_version": evaluation["normalization_version"],
            "xg_present": evaluation["xg_present"],
            "incremental": capability_would_increment(
                candidate, capability, evaluation
            ),
            "content_sha256": row["content_sha256"],
            "payload_size_bytes": row["payload_size_bytes"],
            "collector_version": row["collector_version"],
            "schema_version": row["schema_version"],
            "provenance": "provider_data.ProviderRawSnapshot",
            "independent_raw_path": independent_raw_path,
        }
    candidates = list(grouped.values())
    candidates.sort(key=lambda row: (
        -sum(
            evidence.get("incremental", False)
            for evidence in row["bsd_evidence"].values()
        ),
        -sum(row["api_football_gaps"].values()),
        row["kickoff_utc"],
        str(row["canonical_match_id"]),
    ))
    return {
        "source": {
            "mode": "read_only_postgresql",
            "transaction_read_only": True,
            "exported_at": iso(as_of),
            "selection_version": "bsd_target_selection_v1",
            "gap_policy": (
                "API-Football statistics normalization unsuccessful, actual "
                "two-sided xG absent, or response results empty"
            ),
            "scan_limit": scan_limit,
        },
        "candidates": candidates[:limit],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--limit", type=int, default=24)
    parser.add_argument("--scan-limit", type=int, default=200)
    parser.add_argument("--raw-output-root", type=Path)
    parser.add_argument("--as-of")
    args = parser.parse_args()
    if not 1 <= args.limit <= args.scan_limit <= 10000:
        raise SystemExit("require 1 <= limit <= scan-limit <= 10000")
    if args.raw_output_root and args.scan_limit != args.limit:
        raise SystemExit(
            "--raw-output-root requires --scan-limit equal to --limit"
        )
    as_of = (
        datetime.fromisoformat(args.as_of.replace("Z", "+00:00"))
        if args.as_of else datetime.now(timezone.utc)
    )
    env = load_env(args.env_file)
    import psycopg
    connection = psycopg.connect(
        dbname=env["DB_NAME"], user=env["DB_USER"],
        password=env["DB_PASSWORD"],
        host=env.get("DB_HOST") or "localhost",
        port=env.get("DB_PORT") or "5432",
        options="-c default_transaction_read_only=on",
    )
    try:
        result = export_candidates(
            connection, as_of=as_of, scan_limit=args.scan_limit,
            limit=args.limit, raw_output=args.raw_output_root,
        )
    finally:
        connection.close()
    atomic_json(args.output, result)
    print(json.dumps({
        "output": str(args.output), "candidates": len(result["candidates"]),
        "database_writes": 0,
        "raw_output_root": (
            str(args.raw_output_root) if args.raw_output_root else None
        ),
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
