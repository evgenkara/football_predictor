#!/usr/bin/env python3
"""Freeze minimal read-only inputs for the BSD historical feature bridge."""

from __future__ import annotations

import argparse
import gzip
import json
import sys
from collections import defaultdict
from datetime import timedelta
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.provider_research.bsd_historical_feature_bridge import (
    VERSION,
    atomic_json,
    dt,
    iso,
    normalize_lineups,
    normalize_player_stats,
    normalize_statistics,
    read_jsonl_gz,
    sha256,
    write_jsonl_gz,
)


CAPABILITY = {
    "team_match_stats": "statistics",
    "lineups": "lineups",
    "player_match_stats": "player_stats",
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


def load_candidates(path: Path) -> list[dict[str, Any]]:
    return read_jsonl_gz(path)


def frozen_graph(path: Path) -> tuple[dict[str, dict[str, Any]], dict[int, dict[str, Any]]]:
    by_external: dict[str, dict[str, Any]] = {}
    latest: dict[int, dict[str, Any]] = {}
    for row in read_jsonl_gz(path):
        external = str(row["bsd_event_id"])
        identity = {
            "match_id": int(row["canonical_match_id"]),
            "bsd_event_id": external,
            "identity_version": row["identity_version"],
            "identity_safe": row["identity_safe"],
        }
        prior = by_external.setdefault(external, identity)
        if prior["match_id"] != identity["match_id"] or not identity["identity_safe"]:
            raise ValueError("frozen identity graph is not safe one-to-one")
        if row["capability"] in set(CAPABILITY.values()):
            latest[int(row["snapshot_id"])] = {
                "content_sha256": row["content_sha256"],
                "external": external, "capability": row["capability"],
            }
    canonical = [row["match_id"] for row in by_external.values()]
    if len(canonical) != len(set(canonical)):
        raise ValueError("multiple BSD identities claim one canonical match")
    return by_external, latest


def normalize(capability: str, payload: Any) -> dict[str, Any]:
    payload = payload if isinstance(payload, dict) else {}
    if capability == "statistics":
        return normalize_statistics(payload)
    if capability == "lineups":
        return normalize_lineups(payload)
    if capability == "player_stats":
        return normalize_player_stats(payload)
    raise ValueError(capability)


def export_sources(
    connection, graph: dict[str, dict[str, Any]], frozen_latest: dict[int, dict[str, Any]],
    as_of,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    match_ids = sorted({row["match_id"] for row in graph.values()})
    cursor = connection.cursor()
    cursor.execute("""
      SELECT match.id, match.start_timestamp, match.home_team_id,
             match.away_team_id, home.name, away.name, tournament.name,
             season.name, match.status, match.home_score, match.away_score
      FROM football_match match
      JOIN football_team home ON home.id = match.home_team_id
      JOIN football_team away ON away.id = match.away_team_id
      JOIN football_tournament tournament ON tournament.id = match.tournament_id
      JOIN football_season season ON season.id = match.season_id
      WHERE match.id = ANY(%s)
      ORDER BY match.id
    """, (match_ids,))
    matches = {
        row[0]: {
            "match_id": row[0], "kickoff": iso(row[1]),
            "home_team_id": row[2], "away_team_id": row[3],
            "home_team": row[4], "away_team": row[5],
            "tournament": row[6], "season": row[7], "status": row[8],
            "home_score": row[9], "away_score": row[10], "observations": [],
        }
        for row in cursor.fetchall()
    }
    external_ids = sorted(graph)
    raw_cursor = connection.cursor(name="bsd_feature_raw")
    raw_cursor.itersize = 50
    raw_cursor.execute("""
      SELECT raw.id, raw.external_match_id, raw.capability, raw.fetched_at,
             raw.semantic_status, raw.content_sha256, raw.payload_size_bytes,
             raw.collector_version, raw.schema_version, raw.payload
      FROM provider_data_providerrawsnapshot raw
      JOIN provider_data_provider provider ON provider.id = raw.provider_id
      WHERE provider.slug = 'bsd_football'
        AND raw.external_match_id = ANY(%s)
        AND raw.capability = ANY(%s)
        AND raw.fetched_at <= %s
      ORDER BY raw.external_match_id, raw.capability, raw.fetched_at, raw.id
    """, (external_ids, list(CAPABILITY), as_of))
    seen_frozen = set()
    receipt_count = 0
    for row in raw_cursor:
        (snapshot_id, external, raw_capability, fetched_at, semantic_status,
         content_hash, payload_size, collector_version, schema_version, payload) = row
        identity = graph[str(external)]
        capability = CAPABILITY[raw_capability]
        normalized = normalize(capability, payload)
        matches[identity["match_id"]]["observations"].append({
            "snapshot_id": snapshot_id, "bsd_event_id": str(external),
            "capability": capability, "fetched_at": iso(fetched_at),
            "semantic_status": semantic_status, "content_sha256": content_hash,
            "payload_size_bytes": payload_size,
            "collector_version": collector_version, "schema_version": schema_version,
            "normalized": normalized,
        })
        receipt_count += 1
        if snapshot_id in frozen_latest:
            expected = frozen_latest[snapshot_id]
            if expected["content_sha256"] != content_hash:
                raise ValueError(f"frozen content hash changed for snapshot {snapshot_id}")
            if expected["external"] != str(external) or expected["capability"] != capability:
                raise ValueError(f"frozen snapshot identity changed for {snapshot_id}")
            seen_frozen.add(snapshot_id)
    missing = set(frozen_latest) - seen_frozen
    if missing:
        raise ValueError(f"missing {len(missing)} frozen snapshots")
    for external, identity in graph.items():
        item = matches[identity["match_id"]]
        item["bsd_event_id"] = external
        item["identity_version"] = identity["identity_version"]
        first_seen = {}
        for observation in item["observations"]:
            if observation["normalized"].get("useful"):
                capability = observation["capability"]
                first_seen[capability] = min(
                    first_seen.get(capability, observation["fetched_at"]),
                    observation["fetched_at"],
                )
        for observation in item["observations"]:
            observation["first_seen_at"] = first_seen.get(observation["capability"])
    return [matches[key] for key in sorted(matches)], {
        "matches": len(matches), "receipts": receipt_count,
        "frozen_latest_verified": len(seen_frozen),
    }


API_FIELDS = (
    "home_xg", "away_xg", "home_shots", "away_shots",
    "home_shots_on_goal", "away_shots_on_goal",
    "home_shots_inside_box", "away_shots_inside_box",
    "home_possession", "away_possession", "home_corners", "away_corners",
    "home_passes", "away_passes", "home_passes_accurate", "away_passes_accurate",
)


def export_api_sources(connection, source_rows: list[dict[str, Any]], as_of) -> list[dict[str, Any]]:
    match_ids = [row["match_id"] for row in source_rows]
    cursor = connection.cursor()
    cursor.execute(f"""
      SELECT stats.match_id, raw.fetched_at, {', '.join('stats.' + field for field in API_FIELDS)}
      FROM football_matchstatistics stats
      JOIN football_rawmatchdata raw ON raw.id = stats.raw_source_id
      WHERE stats.provider = 'api_football'
        AND stats.match_id = ANY(%s)
        AND raw.fetched_at <= %s
      ORDER BY stats.match_id
    """, (match_ids, as_of))
    api_by_match = {
        source["match_id"]: {
            **{key: source[key] for key in (
                "match_id", "kickoff", "home_team_id", "away_team_id",
                "home_team", "away_team", "tournament", "season", "status",
                "home_score", "away_score",
            )},
            "observations": [],
        }
        for source in source_rows
    }
    for row in cursor.fetchall():
        match_id, fetched_at, *values = row
        raw = dict(zip(API_FIELDS, values))
        normalized = {
            "home_xg": raw["home_xg"], "away_xg": raw["away_xg"],
            "strict_actual_xg": raw["home_xg"] is not None and raw["away_xg"] is not None,
            "useful": any(value is not None for value in values),
        }
        mapping = {
            "shots": "shots", "shots_on_target": "shots_on_goal",
            "shots_inside_box": "shots_inside_box", "possession": "possession",
            "corners": "corners", "passes": "passes",
            "accurate_passes": "passes_accurate",
        }
        for output, source in mapping.items():
            normalized[f"home_{output}"] = raw.get(f"home_{source}")
            normalized[f"away_{output}"] = raw.get(f"away_{source}")
        for output in ("big_chances", "touches_penalty_area", "tackles",
                       "interceptions", "recoveries"):
            normalized[f"home_{output}"] = None
            normalized[f"away_{output}"] = None
        api_by_match[match_id]["observations"].append({
            "snapshot_id": match_id, "capability": "statistics",
            "fetched_at": iso(fetched_at), "first_seen_at": iso(fetched_at),
            "semantic_status": "success", "content_sha256": None,
            "normalized": normalized,
        })
    raw_cursor = connection.cursor(name="api_feature_raw")
    raw_cursor.itersize = 50
    raw_cursor.execute("""
      SELECT match_id, data_type, fetched_at, data
      FROM football_rawmatchdata
      WHERE provider = 'api_football'
        AND match_id = ANY(%s)
        AND data_type IN ('fixture', 'lineups', 'players')
        AND fetched_at <= %s
      ORDER BY match_id, data_type
    """, (match_ids, as_of))
    raw_by_match: dict[int, dict[str, tuple[Any, Any]]] = defaultdict(dict)
    for match_id, data_type, fetched_at, payload in raw_cursor:
        raw_by_match[match_id][data_type] = (fetched_at, payload)
    for match_id, items in raw_by_match.items():
        fixture = items.get("fixture", (None, {}))[1]
        response = fixture.get("response") if isinstance(fixture, dict) else None
        fixture_item = response[0] if isinstance(response, list) and response else {}
        teams = fixture_item.get("teams") if isinstance(fixture_item, dict) else {}
        home_provider = ((teams or {}).get("home") or {}).get("id")
        away_provider = ((teams or {}).get("away") or {}).get("id")
        if home_provider is None or away_provider is None:
            continue
        if "lineups" in items:
            fetched_at, payload = items["lineups"]
            normalized = normalize_api_lineups(payload, home_provider, away_provider)
            api_by_match[match_id]["observations"].append({
                "snapshot_id": match_id, "capability": "lineups",
                "fetched_at": iso(fetched_at), "first_seen_at": iso(fetched_at),
                "semantic_status": "success" if normalized["useful"] else "empty",
                "content_sha256": None, "normalized": normalized,
            })
        if "players" in items:
            fetched_at, payload = items["players"]
            normalized = normalize_api_players(payload)
            api_by_match[match_id]["observations"].append({
                "snapshot_id": match_id, "capability": "player_stats",
                "fetched_at": iso(fetched_at), "first_seen_at": iso(fetched_at),
                "semantic_status": "success" if normalized["useful"] else "empty",
                "content_sha256": None, "normalized": normalized,
            })
    return [
        api_by_match[key] for key in sorted(api_by_match)
        if api_by_match[key]["observations"]
    ]


def normalize_api_lineups(
    payload: Any, home_provider_team_id: int, away_provider_team_id: int,
) -> dict[str, Any]:
    response = payload.get("response") if isinstance(payload, dict) else None
    response = response if isinstance(response, list) else []
    by_team = {
        str((item.get("team") or {}).get("id")): item
        for item in response if isinstance(item, dict)
    }
    result: dict[str, Any] = {"useful": False}
    for side, team_id in (("home", home_provider_team_id), ("away", away_provider_team_id)):
        item = by_team.get(str(team_id), {})
        starters = item.get("startXI") if isinstance(item, dict) else []
        starters = starters if isinstance(starters, list) else []
        result[f"{side}_starter_ids"] = sorted({
            int(player["player"]["id"])
            for player in starters
            if isinstance(player, dict) and isinstance(player.get("player"), dict)
            and isinstance(player["player"].get("id"), int)
        })
        result[f"{side}_provider_team_id"] = team_id
    result["useful"] = bool(
        result["home_starter_ids"] and result["away_starter_ids"]
    )
    return result


def normalize_api_players(payload: Any) -> dict[str, Any]:
    response = payload.get("response") if isinstance(payload, dict) else None
    response = response if isinstance(response, list) else []
    flattened = []
    for team in response:
        if not isinstance(team, dict):
            continue
        team_id = (team.get("team") or {}).get("id")
        for item in team.get("players") or []:
            if not isinstance(item, dict):
                continue
            stats = item.get("statistics") or []
            stat = stats[0] if stats and isinstance(stats[0], dict) else {}
            games, passes = stat.get("games") or {}, stat.get("passes") or {}
            shots, tackles = stat.get("shots") or {}, stat.get("tackles") or {}
            flattened.append({
                "team_id": team_id,
                "player_id": (item.get("player") or {}).get("id"),
                "minutes_played": games.get("minutes"),
                "rating": games.get("rating"),
                "key_pass": passes.get("key"),
                "total_shots": shots.get("total"),
                "shots_on_target": shots.get("on"),
                "expected_assists": None,
                "total_tackle": tackles.get("total"),
                "interception": tackles.get("interceptions"),
                "ball_recovery": None,
            })
    return normalize_player_stats({"player_stats": flattened})


def export_targets(connection, candidates: list[dict[str, Any]], as_of) -> list[dict[str, Any]]:
    candidate_by_id = {int(row["canonical_match_id"]): row for row in candidates}
    candidate_ids = sorted(candidate_by_id)
    cursor = connection.cursor()
    cursor.execute("""
      SELECT match.id, match.start_timestamp, match.home_team_id,
             match.away_team_id, home.name, away.name, tournament.name, season.name
      FROM football_match match
      JOIN football_team home ON home.id = match.home_team_id
      JOIN football_team away ON away.id = match.away_team_id
      JOIN football_tournament tournament ON tournament.id = match.tournament_id
      JOIN football_season season ON season.id = match.season_id
      WHERE match.id = ANY(%s)
      ORDER BY match.id
    """, (candidate_ids,))
    targets = []
    for row in cursor.fetchall():
        match_id, kickoff = row[0], row[1]
        candidate = candidate_by_id[match_id]
        targets.append({
            "match_id": match_id, "kickoff": iso(kickoff),
            "prediction_cutoff": iso(kickoff - timedelta(hours=24)),
            "home_team_id": row[2], "away_team_id": row[3],
            "home_team": row[4], "away_team": row[5],
            "tournament": row[6], "season": row[7],
            "target_kind": "historical_candidate",
            "bsd_event_id": candidate["bsd_event_id"],
            "identity_version": candidate["identity_version"],
        })
    cursor.execute("""
      SELECT match.id, match.start_timestamp, match.home_team_id,
             match.away_team_id, home.name, away.name, tournament.name, season.name
      FROM football_match match
      JOIN football_team home ON home.id = match.home_team_id
      JOIN football_team away ON away.id = match.away_team_id
      JOIN football_tournament tournament ON tournament.id = match.tournament_id
      JOIN football_season season ON season.id = match.season_id
      WHERE match.start_timestamp > %s
        AND match.start_timestamp <= %s
        AND match.status IN ('scheduled', 'not_started', '')
        AND lower(tournament.name) NOT LIKE '%%friendly%%'
        AND lower(tournament.name) NOT LIKE '%%friendlies%%'
      ORDER BY match.start_timestamp, match.id
    """, (as_of, as_of + timedelta(hours=24)))
    for row in cursor.fetchall():
        kickoff = row[1]
        targets.append({
            "match_id": row[0], "kickoff": iso(kickoff),
            "prediction_cutoff": iso(kickoff - timedelta(hours=24)),
            "home_team_id": row[2], "away_team_id": row[3],
            "home_team": row[4], "away_team": row[5],
            "tournament": row[6], "season": row[7],
            "target_kind": "future_t24",
        })
    return targets


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--coverage", type=Path, required=True)
    parser.add_argument("--candidates", type=Path, required=True)
    parser.add_argument("--historical-manifest", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--as-of", required=True)
    args = parser.parse_args()
    as_of = dt(args.as_of)
    graph, frozen_latest = frozen_graph(args.coverage)
    candidates = load_candidates(args.candidates)
    env = load_env(args.env_file)
    import psycopg
    connection = psycopg.connect(
        dbname=env["DB_NAME"], user=env["DB_USER"], password=env["DB_PASSWORD"],
        host=env.get("DB_HOST") or "localhost", port=env.get("DB_PORT") or "5432",
        options="-c default_transaction_read_only=on",
    )
    try:
        cursor = connection.cursor()
        cursor.execute("SHOW transaction_read_only")
        if cursor.fetchone()[0] != "on":
            raise RuntimeError("database session is not read-only")
        sources, inventory = export_sources(
            connection, graph, frozen_latest, as_of,
        )
        api_sources = export_api_sources(connection, sources, as_of)
        targets = export_targets(connection, candidates, as_of)
    finally:
        connection.close()
    output = args.output_root
    write_jsonl_gz(output / "source_observations.jsonl.gz", sources)
    write_jsonl_gz(output / "api_observations.jsonl.gz", api_sources)
    write_jsonl_gz(output / "targets.jsonl.gz", targets)
    inputs = {
        "coverage": args.coverage, "candidates": args.candidates,
        "historical_manifest": args.historical_manifest,
    }
    manifest = {
        "schema_version": 1, "analysis_version": VERSION, "as_of": iso(as_of),
        "database_transaction_read_only": True,
        "identity_policy": "frozen_safe_one_to_one_without_ambiguous",
        "inputs": {
            name: {"path": str(path), "sha256": sha256(path.read_bytes())}
            for name, path in inputs.items()
        },
        "inventory": {
            **inventory, "api_feature_matches": len(api_sources),
            "api_statistics_matches": sum(
                any(obs["capability"] == "statistics" for obs in row["observations"])
                for row in api_sources
            ),
            "historical_targets": sum(row["target_kind"] == "historical_candidate" for row in targets),
            "future_t24_targets": sum(row["target_kind"] == "future_t24" for row in targets),
        },
        "outputs": {},
        "side_effects": {"http_requests": 0, "database_reads": 1,
                         "database_writes": 0, "production_changes": 0},
    }
    for path in sorted(output.iterdir()):
        if path.name == "snapshot_manifest.json" or not path.is_file():
            continue
        manifest["outputs"][path.name] = {
            "bytes": path.stat().st_size, "sha256": sha256(path.read_bytes()),
        }
    atomic_json(output / "snapshot_manifest.json", manifest)
    print(json.dumps(manifest["inventory"], sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
