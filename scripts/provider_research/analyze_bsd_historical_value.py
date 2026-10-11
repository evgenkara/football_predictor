#!/usr/bin/env python3
"""Read-only full-archive BSD historical-value and causal-coverage audit."""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import math
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.provider_research.bsd_targeted_enrichment import (
    CAPABILITIES,
    atomic_json,
    canonical_bytes,
    evaluate_payload,
    iso,
    sha256,
)

ANALYSIS_VERSION = "bsd_historical_value_p2_v1"
CAPABILITY_BY_DB = {
    contract: name for name, (contract, _endpoint) in CAPABILITIES.items()
}
DB_BY_CAPABILITY = {value: key for key, value in CAPABILITY_BY_DB.items()}

ARCHIVE_SQL = """
WITH latest AS (
  SELECT DISTINCT ON (raw.external_match_id, raw.capability)
    raw.id AS snapshot_id,
    raw.external_match_id,
    raw.capability,
    raw.fetched_at,
    raw.http_status,
    raw.semantic_status,
    raw.content_sha256,
    raw.payload_size_bytes,
    raw.collector_version,
    raw.schema_version,
    raw.payload
  FROM provider_data_providerrawsnapshot raw
  JOIN provider_data_provider provider ON provider.id = raw.provider_id
  WHERE provider.slug = 'bsd_football'
    AND raw.capability IN (
      'team_match_stats', 'lineups', 'player_match_stats', 'events'
    )
    AND raw.fetched_at <= %(as_of)s
  ORDER BY
    raw.external_match_id, raw.capability,
    raw.fetched_at DESC, raw.id DESC
),
safe_links AS (
  SELECT link.*
  FROM provider_data_providermatchlink link
  JOIN provider_data_provider provider ON provider.id = link.provider_id
  WHERE provider.slug = 'bsd_football'
    AND link.is_safe
    AND NOT EXISTS (
      SELECT 1
      FROM provider_data_providerresolutionaudit audit
      WHERE audit.provider_id = provider.id
        AND audit.entity_type = 'match'
        AND audit.external_id = link.external_match_id
        AND audit.decision = 'ambiguous'
    )
    AND NOT EXISTS (
      SELECT 1
      FROM provider_data_providermatchlink collision
      WHERE collision.provider_id = link.provider_id
        AND collision.is_safe
        AND collision.match_id = link.match_id
        AND collision.external_match_id <> link.external_match_id
    )
)
SELECT
  latest.snapshot_id,
  latest.external_match_id AS bsd_event_id,
  latest.capability,
  latest.fetched_at,
  latest.http_status,
  latest.semantic_status AS stored_semantic_status,
  latest.content_sha256,
  latest.payload_size_bytes,
  latest.collector_version,
  latest.schema_version,
  latest.payload,
  link.id AS provider_match_link_id,
  link.match_id AS canonical_match_id,
  link.is_verified,
  link.resolution_method,
  link.confidence,
  link.direct_score,
  link.reverse_score,
  link.margin,
  link.kickoff_delta_seconds,
  link.evidence AS identity_evidence,
  link.source_home_score,
  link.source_away_score,
  match.start_timestamp AS kickoff,
  match.status AS match_status,
  match.home_score,
  match.away_score,
  home.name AS home_team,
  away.name AS away_team,
  tournament.id AS tournament_id,
  tournament.name AS tournament,
  season.id AS season_id,
  season.name AS season,
  api_id.external_id AS api_football_fixture_id,
  api_stats.normalization_status AS api_statistics_status,
  api_lineups.data->'results' AS api_lineups_results,
  api_events.data->'results' AS api_events_results,
  api_players.data->'results' AS api_players_results,
  EXISTS (
    SELECT 1
    FROM football_matchstatistics normalized
    WHERE normalized.match_id = link.match_id
      AND normalized.provider = 'api_football'
      AND normalized.home_xg IS NOT NULL
      AND normalized.away_xg IS NOT NULL
  ) AS api_actual_xg_pair
FROM latest
JOIN safe_links link ON link.external_match_id = latest.external_match_id
JOIN football_match match ON match.id = link.match_id
JOIN football_team home ON home.id = match.home_team_id
JOIN football_team away ON away.id = match.away_team_id
JOIN football_tournament tournament ON tournament.id = match.tournament_id
JOIN football_season season ON season.id = match.season_id
LEFT JOIN football_externalmatchid api_id
  ON api_id.match_id = link.match_id AND api_id.provider = 'api_football'
LEFT JOIN football_rawmatchdata api_stats
  ON api_stats.match_id = link.match_id
 AND api_stats.provider = 'api_football'
 AND api_stats.data_type = 'statistics'
LEFT JOIN football_rawmatchdata api_lineups
  ON api_lineups.match_id = link.match_id
 AND api_lineups.provider = 'api_football'
 AND api_lineups.data_type = 'lineups'
LEFT JOIN football_rawmatchdata api_events
  ON api_events.match_id = link.match_id
 AND api_events.provider = 'api_football'
 AND api_events.data_type = 'event'
LEFT JOIN football_rawmatchdata api_players
  ON api_players.match_id = link.match_id
 AND api_players.provider = 'api_football'
 AND api_players.data_type = 'players'
WHERE link.source_home_score IS NOT NULL
  AND link.source_away_score IS NOT NULL
  AND match.start_timestamp < %(as_of)s
ORDER BY link.match_id, latest.capability
"""

REQUEST_CANDIDATES_SQL = """
WITH latest AS (
  SELECT DISTINCT ON (raw.external_match_id, raw.capability)
    raw.external_match_id, raw.capability, raw.semantic_status
  FROM provider_data_providerrawsnapshot raw
  JOIN provider_data_provider provider ON provider.id = raw.provider_id
  WHERE provider.slug = 'bsd_football'
    AND raw.capability IN (
      'team_match_stats', 'lineups', 'player_match_stats', 'events'
    )
    AND raw.fetched_at <= %(as_of)s
  ORDER BY
    raw.external_match_id, raw.capability,
    raw.fetched_at DESC, raw.id DESC
)
SELECT
  link.match_id AS canonical_match_id,
  link.external_match_id AS bsd_event_id,
  api_id.external_id AS api_football_fixture_id,
  match.start_timestamp AS kickoff,
  home.name AS home_team,
  away.name AS away_team,
  tournament.name AS tournament,
  season.name AS season,
  link.evidence AS identity_evidence,
  api_stats.normalization_status AS api_statistics_status,
  api_lineups.data->'results' AS api_lineups_results,
  api_events.data->'results' AS api_events_results,
  api_players.data->'results' AS api_players_results,
  EXISTS (
    SELECT 1
    FROM football_matchstatistics normalized
    WHERE normalized.match_id = link.match_id
      AND normalized.provider = 'api_football'
      AND normalized.home_xg IS NOT NULL
      AND normalized.away_xg IS NOT NULL
  ) AS api_actual_xg_pair,
  ARRAY(
    SELECT item.capability
    FROM latest item
    WHERE item.external_match_id = link.external_match_id
      AND item.semantic_status IN (
        'success', 'partial', 'empty', 'rate_limited', 'forbidden', 'error'
      )
  ) AS bsd_attempted_capabilities
FROM provider_data_providermatchlink link
JOIN provider_data_provider provider
  ON provider.id = link.provider_id AND provider.slug = 'bsd_football'
JOIN football_match match ON match.id = link.match_id
JOIN football_team home ON home.id = match.home_team_id
JOIN football_team away ON away.id = match.away_team_id
JOIN football_tournament tournament ON tournament.id = match.tournament_id
JOIN football_season season ON season.id = match.season_id
LEFT JOIN football_externalmatchid api_id
  ON api_id.match_id = link.match_id AND api_id.provider = 'api_football'
LEFT JOIN football_rawmatchdata api_stats
  ON api_stats.match_id = link.match_id
 AND api_stats.provider = 'api_football'
 AND api_stats.data_type = 'statistics'
LEFT JOIN football_rawmatchdata api_lineups
  ON api_lineups.match_id = link.match_id
 AND api_lineups.provider = 'api_football'
 AND api_lineups.data_type = 'lineups'
LEFT JOIN football_rawmatchdata api_events
  ON api_events.match_id = link.match_id
 AND api_events.provider = 'api_football'
 AND api_events.data_type = 'event'
LEFT JOIN football_rawmatchdata api_players
  ON api_players.match_id = link.match_id
 AND api_players.provider = 'api_football'
 AND api_players.data_type = 'players'
WHERE link.is_safe
  AND link.source_home_score IS NOT NULL
  AND link.source_away_score IS NOT NULL
  AND match.start_timestamp < %(as_of)s
  AND NOT EXISTS (
    SELECT 1
    FROM provider_data_providerresolutionaudit audit
    WHERE audit.provider_id = provider.id
      AND audit.entity_type = 'match'
      AND audit.external_id = link.external_match_id
      AND audit.decision = 'ambiguous'
  )
  AND NOT EXISTS (
    SELECT 1
    FROM provider_data_providermatchlink collision
    WHERE collision.provider_id = link.provider_id
      AND collision.is_safe
      AND collision.match_id = link.match_id
      AND collision.external_match_id <> link.external_match_id
  )
ORDER BY match.start_timestamp DESC, link.match_id
"""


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


def numeric(value: Any) -> float | None:
    if value is None or isinstance(value, bool) or isinstance(value, (dict, list)):
        return None
    try:
        number = float(str(value).strip().rstrip("%"))
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def result_count(value: Any) -> int:
    if isinstance(value, bool) or value is None:
        return 0
    if isinstance(value, (int, float)):
        return max(0, int(value))
    if isinstance(value, str):
        try:
            return max(0, int(value))
        except ValueError:
            return 0
    if isinstance(value, list):
        return len(value)
    return 0


def is_friendly(tournament: str) -> bool:
    value = str(tournament).casefold()
    return "friendly" in value or "friendlies" in value


def xg_evidence(payload: Any) -> dict[str, Any]:
    payload = payload if isinstance(payload, dict) else {}
    stats = payload.get("stats") if isinstance(payload.get("stats"), dict) else {}
    home = stats.get("home") if isinstance(stats.get("home"), dict) else {}
    away = stats.get("away") if isinstance(stats.get("away"), dict) else {}
    top_estimated = payload.get("xg_estimated")
    expected_pair = (
        numeric(home.get("expected_goals")),
        numeric(away.get("expected_goals")),
    )
    structured = (home.get("xg"), away.get("xg"))
    structured_pair = (
        numeric(structured[0].get("actual"))
        if isinstance(structured[0], dict) else numeric(structured[0]),
        numeric(structured[1].get("actual"))
        if isinstance(structured[1], dict) else numeric(structured[1]),
    )
    structured_flags = (
        structured[0].get("estimated")
        if isinstance(structured[0], dict) else None,
        structured[1].get("estimated")
        if isinstance(structured[1], dict) else None,
    )
    has_expected = all(value is not None for value in expected_pair)
    has_structured = all(value is not None for value in structured_pair)
    published = has_expected or has_structured
    contradictory = bool(
        top_estimated is True
        and any(flag is False for flag in structured_flags)
    )
    strict_actual = bool(
        top_estimated is False
        and (
            has_expected
            or (
                has_structured
                and all(flag in {False, None} for flag in structured_flags)
            )
        )
    )
    if strict_actual:
        classification = "actual_non_estimated"
    elif published and top_estimated is True:
        classification = "estimated"
    elif published:
        classification = "unresolved_estimation_status"
    else:
        classification = "absent"
    values = expected_pair if has_expected else structured_pair
    return {
        "classification": classification,
        "published_pair": published,
        "strict_actual_pair": strict_actual,
        "top_level_estimated": top_estimated,
        "structured_estimated_flags": list(structured_flags),
        "contradictory_flags": contradictory,
        "source_path": (
            "stats.*.expected_goals" if has_expected
            else "stats.*.xg.actual" if has_structured else ""
        ),
        "home_xg": values[0] if published else None,
        "away_xg": values[1] if published else None,
    }


def api_usefulness(row: dict[str, Any]) -> dict[str, bool]:
    return {
        "statistics": row.get("api_statistics_status") == "success",
        "xg": bool(row.get("api_actual_xg_pair")),
        "lineups": result_count(row.get("api_lineups_results")) > 0,
        "events": result_count(row.get("api_events_results")) > 0,
        "player_stats": result_count(row.get("api_players_results")) > 0,
    }


def causal_classification(
    capability: str, *, kickoff: datetime, fetched_at: datetime,
    useful: bool, settled: bool = True,
) -> dict[str, Any]:
    before_kickoff = fetched_at <= kickoff
    prematch_eligible = bool(
        useful and settled and capability == "lineups" and before_kickoff
    )
    historical_eligible = bool(useful and settled)
    if prematch_eligible:
        causal_role = "direct_prematch"
    elif historical_eligible:
        causal_role = "postmatch_history_for_later_fixtures"
    else:
        causal_role = "not_usable"
    return {
        "fetched_before_kickoff": before_kickoff,
        "direct_prematch_feature_eligible": prematch_eligible,
        "historical_training_eligible": historical_eligible,
        "causal_role": causal_role,
        "available_for_predictions_after": (
            iso(max(kickoff, fetched_at)) if historical_eligible else None
        ),
    }


def _jsonable(value: Any) -> Any:
    if isinstance(value, datetime):
        return iso(value)
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


def write_csv(path: Path, rows: list[dict[str, Any]], fields: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle, fieldnames=fields, lineterminator="\n"
        )
        writer.writeheader()
        for row in rows:
            writer.writerow({field: row.get(field) for field in fields})


def write_jsonl_gz(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as raw:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as zipped:
            for row in rows:
                zipped.write(canonical_bytes(row) + b"\n")


def inventory(connection, *, as_of: datetime) -> dict[str, Any]:
    cursor = connection.cursor()
    cursor.execute("""
      SELECT
        raw.capability, raw.semantic_status, count(*),
        count(DISTINCT raw.external_match_id),
        min(raw.fetched_at), max(raw.fetched_at),
        coalesce(sum(raw.payload_size_bytes), 0)
      FROM provider_data_providerrawsnapshot raw
      JOIN provider_data_provider provider ON provider.id = raw.provider_id
      WHERE provider.slug = 'bsd_football'
        AND raw.fetched_at <= %(as_of)s
      GROUP BY raw.capability, raw.semantic_status
      ORDER BY raw.capability, raw.semantic_status
    """, {"as_of": as_of})
    rows = [{
        "capability": row[0], "semantic_status": row[1],
        "receipts": row[2], "external_matches": row[3],
        "first_fetched_at": iso(row[4]), "last_fetched_at": iso(row[5]),
        "payload_bytes": int(row[6]),
    } for row in cursor.fetchall()]
    cursor.execute("""
      SELECT
        count(*) FILTER (WHERE link.is_safe),
        count(*) FILTER (WHERE link.is_safe AND link.is_verified),
        count(*) FILTER (
          WHERE link.is_safe AND EXISTS (
            SELECT 1 FROM provider_data_providerresolutionaudit audit
            WHERE audit.provider_id = provider.id
              AND audit.entity_type = 'match'
              AND audit.external_id = link.external_match_id
              AND audit.decision = 'ambiguous'
          )
        )
      FROM provider_data_providermatchlink link
      JOIN provider_data_provider provider ON provider.id = link.provider_id
      WHERE provider.slug = 'bsd_football'
    """)
    safe, verified, ambiguous = cursor.fetchone()
    cursor.execute("""
      SELECT count(*)
      FROM provider_data_providermatchlink link
      JOIN provider_data_provider provider ON provider.id = link.provider_id
      WHERE provider.slug = 'bsd_football'
        AND link.is_safe
        AND EXISTS (
          SELECT 1
          FROM provider_data_providermatchlink collision
          WHERE collision.provider_id = link.provider_id
            AND collision.is_safe
            AND collision.match_id = link.match_id
            AND collision.external_match_id <> link.external_match_id
        )
    """)
    duplicate_canonical_claims = cursor.fetchone()[0]
    return {
        "receipt_groups": rows,
        "total_receipts": sum(row["receipts"] for row in rows),
        "total_payload_bytes": sum(row["payload_bytes"] for row in rows),
        "identity_graph": {
            "safe_links": safe, "manually_verified_links": verified,
            "safe_links_with_ambiguous_audit": ambiguous,
            "safe_links_with_duplicate_canonical_claim": (
                duplicate_canonical_claims
            ),
        },
    }


def xg_receipt_investigation(
    connection, *, as_of: datetime
) -> dict[str, Any]:
    cursor = connection.cursor(name="bsd_xg_receipts")
    cursor.itersize = 500
    cursor.execute("""
      SELECT raw.id, raw.external_match_id, raw.fetched_at, raw.payload
      FROM provider_data_providerrawsnapshot raw
      JOIN provider_data_provider provider ON provider.id = raw.provider_id
      WHERE provider.slug = 'bsd_football'
        AND raw.capability = 'team_match_stats'
        AND raw.fetched_at <= %(as_of)s
      ORDER BY raw.external_match_id, raw.fetched_at, raw.id
    """, {"as_of": as_of})
    counts = Counter()
    event_classes: dict[str, set[str]] = defaultdict(set)
    event_receipts = Counter()
    known_sample = []
    for snapshot_id, external_id, fetched_at, payload in cursor:
        evidence = xg_evidence(payload)
        classification = evidence["classification"]
        counts[classification] += 1
        counts["published_pair"] += int(evidence["published_pair"])
        counts["strict_actual_pair"] += int(evidence["strict_actual_pair"])
        counts["contradictory_flags"] += int(
            evidence["contradictory_flags"]
        )
        event_id = str(external_id)
        event_classes[event_id].add(classification)
        event_receipts[event_id] += 1
        if event_id == "216373":
            known_sample.append({
                "snapshot_id": snapshot_id,
                "fetched_at": iso(fetched_at),
                **evidence,
            })
    return {
        "all_statistics_receipts": sum(event_receipts.values()),
        "all_receipt_classification": dict(counts),
        "unique_events": len(event_receipts),
        "events_with_multiple_receipts": sum(
            count > 1 for count in event_receipts.values()
        ),
        "events_with_classification_change": sum(
            len(classes) > 1 for classes in event_classes.values()
        ),
        "known_previous_sample_event_216373": known_sample,
        "strict_policy": (
            "numeric pair plus explicit top-level xg_estimated=false; "
            "estimated or contradictory values are excluded"
        ),
    }


def compare_prior_xg_claim(
    path: Path | None, investigation: dict[str, Any]
) -> dict[str, Any]:
    if path is None or not path.is_file():
        return {"available": False}
    prior = json.loads(path.read_text(encoding="utf-8"))
    stats = (prior.get("capabilities") or {}).get(
        "team_match_stats", {}
    )
    values = stats.get("actual_values") or {}
    claim = {
        "external_match_id": str(stats.get("external_match_id") or ""),
        "home_xg": numeric(values.get("home_xg")),
        "away_xg": numeric(values.get("away_xg")),
    }
    current = investigation.get(
        "known_previous_sample_event_216373", []
    )
    value_reproduced = any(
        item.get("home_xg") == claim["home_xg"]
        and item.get("away_xg") == claim["away_xg"]
        for item in current
    )
    return {
        "available": True, "source_path": str(path),
        "source_sha256": sha256(path.read_bytes()),
        "prior_claim": claim,
        "current_receipts_for_event": current,
        "claimed_values_reproduced": value_reproduced,
        "finding": (
            "prior compact replay is not reproducible from the current "
            "immutable snapshot: values differ and the current receipt is "
            "explicitly estimated"
            if not value_reproduced else
            "prior values reproduced; strict estimation policy still applies"
        ),
    }


def filesystem_inventory(roots: list[Path]) -> dict[str, Any]:
    capability_counts = Counter()
    original_snapshot_ids = set()
    content_hashes = set()
    invalid_metadata = 0
    receipts = 0
    for root in roots:
        if not root.is_dir():
            continue
        for path in root.glob("**/*.meta.json"):
            if "bsd" not in str(path).casefold():
                continue
            try:
                row = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                invalid_metadata += 1
                continue
            if row.get("provider") not in {None, "bsd_football"}:
                continue
            receipts += 1
            capability_counts[str(row.get("capability") or "unknown")] += 1
            if row.get("original_snapshot_id") is not None:
                original_snapshot_ids.add(str(row["original_snapshot_id"]))
            if row.get("content_sha256"):
                content_hashes.add(str(row["content_sha256"]))
    return {
        "roots": [str(root) for root in roots],
        "metadata_receipts": receipts,
        "capabilities": dict(sorted(capability_counts.items())),
        "receipts_linked_to_database_snapshot": len(original_snapshot_ids),
        "unique_content_sha256": len(content_hashes),
        "invalid_metadata": invalid_metadata,
        "interpretation": (
            "filesystem detail receipts with original_snapshot_id are "
            "mirrors of PostgreSQL RAW and are not counted twice"
        ),
    }


def analyze_archive(connection, *, as_of: datetime) -> tuple[
    dict[str, Any], list[dict[str, Any]], list[dict[str, Any]],
    list[dict[str, Any]],
]:
    cursor = connection.cursor(name="bsd_historical_archive")
    cursor.itersize = 500
    cursor.execute(ARCHIVE_SQL, {"as_of": as_of})
    columns = [item.name for item in cursor.description]
    capability_counts = defaultdict(Counter)
    xg_counts = Counter()
    identity_versions = Counter()
    league_season = defaultdict(Counter)
    match_rows = []
    feature_matches: dict[str, dict[str, Any]] = {}
    feature_exclusions = Counter()
    for values in cursor:
        row = dict(zip(columns, values))
        capability = CAPABILITY_BY_DB[row["capability"]]
        identity_version = (
            (row["identity_evidence"] or {}).get("identity_version")
            or "legacy_safe_link_version_unrecorded"
        )
        identity_versions[identity_version] += 1
        evaluation = evaluate_payload(
            capability, row["payload"], row["http_status"]
        )
        xg = xg_evidence(row["payload"]) if capability == "statistics" else None
        if xg is not None:
            evaluation["xg_present"] = xg["strict_actual_pair"]
            xg_counts[xg["classification"]] += 1
            xg_counts["published_pair"] += int(xg["published_pair"])
            xg_counts["strict_actual_pair"] += int(xg["strict_actual_pair"])
            xg_counts["contradictory_flags"] += int(xg["contradictory_flags"])
        api = api_usefulness(row)
        useful = bool(evaluation["useful"])
        incremental = bool(
            useful and not api[capability]
        )
        strict_xg_incremental = bool(
            capability == "statistics"
            and xg and xg["strict_actual_pair"] and not api["xg"]
        )
        causal = causal_classification(
            capability, kickoff=row["kickoff"],
            fetched_at=row["fetched_at"], useful=useful, settled=True,
        )
        counts = capability_counts[capability]
        counts["latest_safe_receipts"] += 1
        counts["useful_matches"] += int(useful)
        counts["api_useful_matches"] += int(api[capability])
        counts["incremental_matches"] += int(incremental)
        counts["historical_training_eligible"] += int(
            causal["historical_training_eligible"]
        )
        counts["direct_prematch_feature_eligible"] += int(
            causal["direct_prematch_feature_eligible"]
        )
        counts["postmatch_history_only"] += int(
            causal["causal_role"] == "postmatch_history_for_later_fixtures"
        )
        if capability == "statistics":
            counts["strict_actual_xg_matches"] += int(
                bool(xg and xg["strict_actual_pair"])
            )
            counts["strict_actual_xg_incremental_matches"] += int(
                strict_xg_incremental
            )
        group = league_season[(
            row["tournament"], row["season"], capability,
        )]
        group["safe_receipts"] += 1
        group["useful_matches"] += int(useful)
        group["api_useful_matches"] += int(api[capability])
        group["incremental_matches"] += int(incremental)
        group["historical_training_eligible"] += int(
            causal["historical_training_eligible"]
        )
        group["direct_prematch_feature_eligible"] += int(
            causal["direct_prematch_feature_eligible"]
        )
        group["strict_actual_xg_matches"] += int(
            bool(xg and xg["strict_actual_pair"])
        )
        compact = {
            "canonical_match_id": row["canonical_match_id"],
            "bsd_event_id": str(row["bsd_event_id"]),
            "api_football_fixture_id": str(
                row["api_football_fixture_id"] or ""
            ),
            "tournament": row["tournament"], "season": row["season"],
            "kickoff_utc": iso(row["kickoff"]),
            "capability": capability,
            "bsd_useful": useful,
            "api_football_useful": api[capability],
            "incremental": incremental,
            "strict_actual_xg": bool(xg and xg["strict_actual_pair"]),
            "strict_actual_xg_incremental": strict_xg_incremental,
            "source_fetched_at": iso(row["fetched_at"]),
            "causal_role": causal["causal_role"],
            "available_for_predictions_after": causal[
                "available_for_predictions_after"
            ],
            "normalization_quality": evaluation["quality"],
            "xg_evidence": xg,
            "snapshot_id": row["snapshot_id"],
            "content_sha256": row["content_sha256"],
            "identity_version": (
                identity_version
            ),
            "identity_safe": True,
            "identity_verified": bool(row["is_verified"]),
        }
        match_rows.append(compact)
        if (incremental or strict_xg_incremental) and not is_friendly(
            row["tournament"]
        ):
            key = str(row["canonical_match_id"])
            candidate = feature_matches.setdefault(key, {
                "canonical_match_id": row["canonical_match_id"],
                "bsd_event_id": str(row["bsd_event_id"]),
                "api_football_fixture_id": str(
                    row["api_football_fixture_id"] or ""
                ),
                "home_team": row["home_team"],
                "away_team": row["away_team"],
                "tournament": row["tournament"],
                "season": row["season"],
                "kickoff_utc": iso(row["kickoff"]),
                "identity_version": compact["identity_version"],
                "provider_match_link_id": row["provider_match_link_id"],
                "identity_verified": bool(row["is_verified"]),
                "candidate_status": (
                    "shadow_needs_identity_version_provenance"
                    if identity_version == "legacy_safe_link_version_unrecorded"
                    else "shadow_ready_for_offline_feature_review"
                ),
                "production_admitted": False,
                "automatic_training_enabled": False,
                "feature_families": [],
                "source_available_at": {},
                "causal_policy": (
                    "use only for later fixtures with cutoff strictly after "
                    "source_available_at"
                ),
            })
            families = []
            if incremental:
                families.append(f"{capability}_history")
            if strict_xg_incremental:
                families.append("actual_xg_history")
            for family in families:
                if family not in candidate["feature_families"]:
                    candidate["feature_families"].append(family)
                candidate["source_available_at"][family] = iso(
                    row["fetched_at"]
                )
        elif incremental or strict_xg_incremental:
            feature_exclusions["friendly_competition"] += 1
    league_rows = []
    for (tournament, season, capability), counts in sorted(
        league_season.items()
    ):
        league_rows.append({
            "tournament": tournament, "season": season,
            "capability": capability, **dict(counts),
        })
    feature_rows = sorted(
        feature_matches.values(),
        key=lambda row: (
            row["kickoff_utc"], row["canonical_match_id"]
        ),
    )
    for row in feature_rows:
        row["feature_families"].sort()
    summary = {
        "capabilities": {
            capability: dict(capability_counts[capability])
            for capability in CAPABILITIES
        },
        "xg_investigation": dict(xg_counts),
        "latest_safe_match_capability_rows": len(match_rows),
        "distinct_safe_matches": len({
            row["canonical_match_id"] for row in match_rows
        }),
        "feature_candidate_matches": len(feature_rows),
        "feature_candidate_exclusions": dict(feature_exclusions),
        "identity_versions_by_match_capability": dict(identity_versions),
        "as_of": iso(as_of),
    }
    return summary, match_rows, league_rows, feature_rows


def endpoint_candidates(
    connection, *, as_of: datetime, archive_summary: dict[str, Any],
    limit: int,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    rates = {}
    for capability, counts in archive_summary["capabilities"].items():
        attempted = counts.get("latest_safe_receipts", 0)
        rates[capability] = (
            counts.get("useful_matches", 0) / attempted if attempted else 0.0
        )
    stats = archive_summary["capabilities"]["statistics"]
    xg_rate = (
        stats.get("strict_actual_xg_matches", 0)
        / stats.get("latest_safe_receipts", 1)
    )
    cursor = connection.cursor(name="bsd_request_candidates")
    cursor.itersize = 1000
    cursor.execute(REQUEST_CANDIDATES_SQL, {"as_of": as_of})
    columns = [item.name for item in cursor.description]
    endpoint_counts = defaultdict(Counter)
    rows = []
    excluded_friendly_matches = set()
    weights = {
        "statistics": 2.0, "lineups": 2.0,
        "events": 2.0, "player_stats": 1.0,
    }
    for values in cursor:
        row = dict(zip(columns, values))
        if is_friendly(row["tournament"]):
            excluded_friendly_matches.add(row["canonical_match_id"])
            continue
        api = api_usefulness(row)
        attempted = set(row["bsd_attempted_capabilities"] or [])
        needs = {
            "statistics": (
                not api["statistics"] or not api["xg"]
            ),
            "lineups": not api["lineups"],
            "events": not api["events"],
            "player_stats": not api["player_stats"],
        }
        for capability in CAPABILITIES:
            db_capability = DB_BY_CAPABILITY[capability]
            if not needs[capability]:
                endpoint_counts[capability]["api_already_useful"] += 1
                continue
            if db_capability in attempted:
                endpoint_counts[capability]["bsd_already_attempted"] += 1
                continue
            expected_rate = (
                max(rates["statistics"], xg_rate)
                if capability == "statistics" else rates[capability]
            )
            score = weights[capability] * expected_rate
            if capability == "statistics" and not api["xg"]:
                score += 3.0 * xg_rate
            endpoint_counts[capability]["eligible_missing_requests"] += 1
            candidate = {
                "canonical_match_id": row["canonical_match_id"],
                "bsd_event_id": str(row["bsd_event_id"]),
                "api_football_fixture_id": str(
                    row["api_football_fixture_id"] or ""
                ),
                "home_team": row["home_team"],
                "away_team": row["away_team"],
                "tournament": row["tournament"],
                "season": row["season"],
                "kickoff_utc": iso(row["kickoff"]),
                "capability": capability,
                "endpoint": CAPABILITIES[capability][1].format(
                    event_id=row["bsd_event_id"]
                ),
                "identity_version": (
                    (row["identity_evidence"] or {}).get("identity_version")
                    or "legacy_safe_link_version_unrecorded"
                ),
                "api_football_gap": True,
                "expected_useful_rate_from_archive": round(expected_rate, 6),
                "strict_actual_xg_rate_from_archive": (
                    round(xg_rate, 6)
                    if capability == "statistics" else None
                ),
                "priority_score": round(score, 6),
                "http_approved": False,
                "quota_confirmed": False,
            }
            rows.append(candidate)
    rows.sort(key=lambda row: (
        -row["priority_score"],
        -datetime.fromisoformat(
            row["kickoff_utc"].replace("Z", "+00:00")
        ).timestamp(),
        row["canonical_match_id"], row["capability"],
    ))
    overview = {}
    for capability in CAPABILITIES:
        counts = endpoint_counts[capability]
        overview[capability] = {
            **dict(counts),
            "empirical_useful_rate": round(rates[capability], 6),
            "expected_useful_per_100_requests": round(
                100 * rates[capability], 2
            ),
        }
        if capability == "statistics":
            overview[capability][
                "strict_actual_xg_rate"
            ] = round(xg_rate, 6)
    return {
        "status": "planning_only_quota_unconfirmed",
        "http_requests": 0, "quota_units": 0,
        "ranking_method": (
            "API-Football gap, no prior BSD endpoint attempt, then empirical "
            "full-archive useful-response rate; statistics receives an "
            "explicit strict-xG value component"
        ),
        "priority_weights": {
            "statistics": 2.0, "strict_actual_xg": 3.0,
            "lineups": 2.0, "events": 2.0, "player_stats": 1.0,
        },
        "endpoints": overview,
        "candidate_rows_total": len(rows),
        "candidate_rows_exported": min(limit, len(rows)),
        "excluded_friendly_matches": len(excluded_friendly_matches),
    }, rows[:limit]


def build_report(
    *, inventory_data: dict[str, Any], archive_summary: dict[str, Any],
    endpoint_summary: dict[str, Any],
    xg_receipts: dict[str, Any], as_of: datetime,
) -> dict[str, Any]:
    capabilities = archive_summary["capabilities"]
    incremental = {
        capability: capabilities[capability].get("incremental_matches", 0)
        for capability in CAPABILITIES
    }
    incremental["xg"] = capabilities["statistics"].get(
        "strict_actual_xg_incremental_matches", 0
    )
    causal = {
        capability: {
            "historical_training_eligible": counts.get(
                "historical_training_eligible", 0
            ),
            "direct_prematch_feature_eligible": counts.get(
                "direct_prematch_feature_eligible", 0
            ),
            "postmatch_history_only": counts.get(
                "postmatch_history_only", 0
            ),
        }
        for capability, counts in capabilities.items()
    }
    return {
        "schema_version": 1, "analysis_version": ANALYSIS_VERSION,
        "generated_at": iso(as_of), "mode": "read_only_offline",
        "http_requests": 0, "quota_units": 0,
        "database_writes": 0, "production_writes": 0,
        "model_retraining": False, "product_admission": False,
        "inventory": inventory_data,
        "coverage": {
            "distinct_safe_matches_with_latest_raw": archive_summary[
                "distinct_safe_matches"
            ],
            "latest_safe_match_capability_rows": archive_summary[
                "latest_safe_match_capability_rows"
            ],
            "real_incremental_matches_vs_api_football": incremental,
            "by_capability": capabilities,
        },
        "causal_coverage": causal,
        "xg_investigation": {
            **xg_receipts,
            "latest_safe_settled_match_classification": archive_summary[
                "xg_investigation"
            ],
        },
        "feature_candidate_matches": archive_summary[
            "feature_candidate_matches"
        ],
        "feature_candidate_exclusions": archive_summary[
            "feature_candidate_exclusions"
        ],
        "identity_versions_by_match_capability": archive_summary[
            "identity_versions_by_match_capability"
        ],
        "future_endpoint_value": endpoint_summary,
        "safety": {
            "identity_policy": (
                "existing is_safe links only; ambiguous audits and duplicate "
                "safe claims on one canonical match excluded"
            ),
            "manual_verification_required_for_product": True,
            "raw_is_training_history_only_after_recorded_availability": True,
            "campaign_changed": False, "odds_shadow_changed": False,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--as-of", required=True)
    parser.add_argument("--request-candidate-limit", type=int, default=200)
    parser.add_argument(
        "--extra-raw-root", type=Path, action="append", default=[]
    )
    parser.add_argument("--prior-xg-report", type=Path)
    args = parser.parse_args()
    as_of = datetime.fromisoformat(
        args.as_of.replace("Z", "+00:00")
    ).astimezone(timezone.utc)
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
        check = connection.cursor()
        check.execute("SHOW transaction_read_only")
        if check.fetchone()[0] != "on":
            raise RuntimeError("database session is not read-only")
        inventory_data = inventory(connection, as_of=as_of)
        inventory_data["filesystem_archives"] = filesystem_inventory(
            args.extra_raw_root
        )
        xg_receipts = xg_receipt_investigation(connection, as_of=as_of)
        xg_receipts["prior_report_comparison"] = compare_prior_xg_claim(
            args.prior_xg_report, xg_receipts
        )
        summary, match_rows, league_rows, feature_rows = analyze_archive(
            connection, as_of=as_of
        )
        endpoint_summary, request_rows = endpoint_candidates(
            connection, as_of=as_of, archive_summary=summary,
            limit=args.request_candidate_limit,
        )
    finally:
        connection.close()
    output = args.output_root
    report = build_report(
        inventory_data=inventory_data, archive_summary=summary,
        endpoint_summary=endpoint_summary, xg_receipts=xg_receipts,
        as_of=as_of,
    )
    atomic_json(output / "historical_value_report.json", report)
    atomic_json(output / "endpoint_value_plan.json", {
        **endpoint_summary, "candidates": request_rows,
    })
    write_jsonl_gz(
        output / "match_capability_coverage.jsonl.gz", match_rows
    )
    write_jsonl_gz(
        output / "feature_pipeline_candidates.jsonl.gz", feature_rows
    )
    league_fields = [
        "tournament", "season", "capability", "safe_receipts",
        "useful_matches", "api_useful_matches", "incremental_matches",
        "historical_training_eligible",
        "direct_prematch_feature_eligible", "strict_actual_xg_matches",
    ]
    write_csv(
        output / "league_season_capability_coverage.csv",
        league_rows, league_fields,
    )
    manifest = {
        "analysis_version": ANALYSIS_VERSION, "generated_at": iso(as_of),
        "inputs": {
            "provider": "bsd_football",
            "as_of": iso(as_of),
            "database_transaction_read_only": True,
            "identity_policy": (
                "is_safe_and_not_ambiguous_and_one_to_one"
            ),
            "filesystem_raw_roots": [
                str(path) for path in args.extra_raw_root
            ],
            "prior_xg_report": (
                {
                    "path": str(args.prior_xg_report),
                    "sha256": sha256(args.prior_xg_report.read_bytes()),
                }
                if args.prior_xg_report and args.prior_xg_report.is_file()
                else None
            ),
        },
        "outputs": {},
        "side_effects": {
            "http_requests": 0, "quota_units": 0,
            "database_writes": 0, "production_writes": 0,
        },
    }
    for path in sorted(output.iterdir()):
        if path.name == "reproducibility_manifest.json" or not path.is_file():
            continue
        manifest["outputs"][path.name] = {
            "sha256": sha256(path.read_bytes()),
            "bytes": path.stat().st_size,
        }
    atomic_json(output / "reproducibility_manifest.json", manifest)
    print(json.dumps({
        "output_root": str(output),
        "safe_matches": summary["distinct_safe_matches"],
        "feature_candidates": len(feature_rows),
        "http_requests": 0, "quota_units": 0, "database_writes": 0,
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
