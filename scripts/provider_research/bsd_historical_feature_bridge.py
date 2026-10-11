#!/usr/bin/env python3
"""Pure, deterministic BSD historical team-feature bridge.

The builder reads frozen JSONL snapshots only.  It deliberately has no Django,
database, network, model-training, or product integration dependency.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import math
from bisect import bisect_left
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import mean, median
from typing import Any, Iterable


VERSION = "bsd_historical_feature_bridge_v1"
OBSERVED = "OBSERVED_AS_OF"
RETROSPECTIVE = "RETROSPECTIVE_RECONSTRUCTED"
DOMAINS = (OBSERVED, RETROSPECTIVE)
WINDOWS = (3, 5, 10)
MIN_PLAYER_MATCHES = 3
MIN_MATCH_COMPLETION_LAG = timedelta(hours=3)
TEAM_STAT_FIELDS = (
    "xg_for", "xg_against", "shots_for", "shots_against",
    "shots_on_target_for", "shots_on_target_against",
    "shots_inside_box_for", "shots_inside_box_against",
    "possession_for", "possession_against", "corners_for",
    "corners_against", "passes_for", "passes_against",
    "accurate_passes_for", "accurate_passes_against",
    "big_chances_for", "big_chances_against",
    "touches_penalty_area_for", "touches_penalty_area_against",
    "tackles_for", "tackles_against", "interceptions_for",
    "interceptions_against", "recoveries_for", "recoveries_against",
)
PLAYER_FIELDS = (
    "weighted_rating", "key_passes", "shots", "shots_on_target",
    "expected_assists", "tackles", "interceptions", "recoveries",
)


def dt(value: str | datetime) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00")) \
        if isinstance(value, str) else value
    if parsed.tzinfo is None:
        raise ValueError("timezone-aware timestamp required")
    return parsed.astimezone(timezone.utc)


def iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def numeric(value: Any) -> float | None:
    if value is None or isinstance(value, (bool, dict, list)):
        return None
    try:
        result = float(str(value).strip().rstrip("%"))
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def canonical_bytes(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_jsonl_gz(path: Path) -> list[dict[str, Any]]:
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def write_jsonl_gz(path: Path, rows: Iterable[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as raw:
        with gzip.GzipFile(
            filename="", mode="wb", fileobj=raw, mtime=0, compresslevel=6,
        ) as zipped:
            for row in rows:
                zipped.write(canonical_bytes(row) + b"\n")


def atomic_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_bytes(canonical_bytes(value) + b"\n")
    temporary.replace(path)


def strict_actual_xg(payload: dict[str, Any]) -> tuple[float, float] | None:
    """Return xG only when the receipt explicitly says it is not estimated."""
    if payload.get("xg_estimated") is not False:
        return None
    stats = payload.get("stats") if isinstance(payload.get("stats"), dict) else {}
    home = stats.get("home") if isinstance(stats.get("home"), dict) else {}
    away = stats.get("away") if isinstance(stats.get("away"), dict) else {}
    structured = home.get("xg"), away.get("xg")
    structured_flags = [
        value.get("estimated") for value in structured if isinstance(value, dict)
    ]
    if any(flag is True for flag in structured_flags):
        return None
    expected = numeric(home.get("expected_goals")), numeric(away.get("expected_goals"))
    if all(value is not None for value in expected):
        return expected  # type: ignore[return-value]
    if not all(isinstance(value, dict) for value in structured):
        return None
    if any(value.get("estimated") not in (False, None) for value in structured):
        return None
    values = numeric(structured[0].get("actual")), numeric(structured[1].get("actual"))
    return values if all(value is not None for value in values) else None  # type: ignore[return-value]


STAT_KEYS = {
    "shots": "total_shots", "shots_on_target": "shots_on_target",
    "shots_inside_box": "shots_inside_box", "possession": "ball_possession",
    "corners": "corner_kicks", "passes": "passes",
    "accurate_passes": "accurate_passes", "big_chances": "big_chances",
    "touches_penalty_area": "touches_in_penalty_area",
    "tackles": "total_tackles", "interceptions": "interceptions",
    "recoveries": "recoveries",
}


def normalize_statistics(payload: dict[str, Any]) -> dict[str, Any]:
    stats = payload.get("stats") if isinstance(payload.get("stats"), dict) else {}
    home = stats.get("home") if isinstance(stats.get("home"), dict) else {}
    away = stats.get("away") if isinstance(stats.get("away"), dict) else {}
    values: dict[str, Any] = {}
    for output, source in STAT_KEYS.items():
        values[f"home_{output}"] = numeric(home.get(source))
        values[f"away_{output}"] = numeric(away.get(source))
    xg = strict_actual_xg(payload)
    values["home_xg"] = xg[0] if xg else None
    values["away_xg"] = xg[1] if xg else None
    values["strict_actual_xg"] = xg is not None
    values["useful"] = any(
        value is not None for key, value in values.items()
        if key not in {"strict_actual_xg", "useful"}
    )
    return values


def normalize_lineups(payload: dict[str, Any]) -> dict[str, Any]:
    lineups = payload.get("lineups") if isinstance(payload.get("lineups"), dict) else {}
    result: dict[str, Any] = {"useful": False}
    for side in ("home", "away"):
        item = lineups.get(side) if isinstance(lineups.get(side), dict) else {}
        players = item.get("players") if isinstance(item.get("players"), list) else []
        ids = sorted({
            int(player["id"]) for player in players
            if isinstance(player, dict) and isinstance(player.get("id"), int)
        })
        result[f"{side}_starter_ids"] = ids
        result[f"{side}_provider_team_id"] = item.get("team_id")
    result["useful"] = bool(
        result["home_starter_ids"] and result["away_starter_ids"]
    )
    return result


def normalize_player_stats(payload: dict[str, Any]) -> dict[str, Any]:
    players = payload.get("player_stats") \
        if isinstance(payload.get("player_stats"), list) else []
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for player in players:
        if isinstance(player, dict) and player.get("team_id") is not None:
            grouped[str(player["team_id"])].append(player)
    teams = {}
    for team_id, rows in grouped.items():
        minutes = [numeric(row.get("minutes_played")) for row in rows]
        ratings = [numeric(row.get("rating")) for row in rows]
        weighted = [
            (rating, minute) for rating, minute in zip(ratings, minutes)
            if rating is not None and minute is not None and minute > 0
        ]
        total_minutes = sum(minute for _rating, minute in weighted)
        teams[team_id] = {
            "players": len(rows),
            "weighted_rating": (
                sum(rating * minute for rating, minute in weighted) / total_minutes
                if total_minutes else None
            ),
            "key_passes": _sum_present(rows, "key_pass"),
            "shots": _sum_present(rows, "total_shots"),
            "shots_on_target": _sum_present(rows, "shots_on_target"),
            "expected_assists": _sum_present(rows, "expected_assists"),
            "tackles": _sum_present(rows, "total_tackle"),
            "interceptions": _sum_present(rows, "interception"),
            "recoveries": _sum_present(rows, "ball_recovery"),
        }
    return {"useful": len(teams) == 2, "teams": teams}


def _sum_present(rows: list[dict[str, Any]], field: str) -> float | None:
    values = [numeric(row.get(field)) for row in rows]
    present = [value for value in values if value is not None]
    return sum(present) if present else None


def select_observation(
    observations: list[dict[str, Any]], capability: str,
    cutoff: datetime, domain: str, snapshot_as_of: datetime,
) -> dict[str, Any] | None:
    limit = cutoff if domain == OBSERVED else snapshot_as_of
    eligible = [
        row for row in observations
        if row["capability"] == capability and dt(row["fetched_at"]) <= limit
    ]
    if not eligible:
        return None
    return max(eligible, key=lambda row: (dt(row["fetched_at"]), row["snapshot_id"]))


def _perspective(record: dict[str, Any], team_id: int) -> dict[str, Any]:
    home = record["home_team_id"] == team_id
    prefix, opponent = ("home", "away") if home else ("away", "home")
    stats = record.get("statistics") or {}
    values: dict[str, Any] = {
        "match_id": record["match_id"], "kickoff": record["kickoff"],
        "venue": "HOME" if home else "AWAY",
        "statistics_available_at": record.get("statistics_available_at"),
        "lineup_available_at": record.get("lineup_available_at"),
        "player_stats_available_at": record.get("player_stats_available_at"),
        "starter_ids": (record.get("lineups") or {}).get(f"{prefix}_starter_ids"),
    }
    for field in STAT_KEYS:
        values[f"{field}_for"] = stats.get(f"{prefix}_{field}")
        values[f"{field}_against"] = stats.get(f"{opponent}_{field}")
    values["xg_for"] = stats.get(f"{prefix}_xg")
    values["xg_against"] = stats.get(f"{opponent}_xg")
    player = record.get("player_stats_by_side") or {}
    values["player"] = player.get(prefix)
    return values


def materialize_match(
    source: dict[str, Any], cutoff: datetime, domain: str,
    snapshot_as_of: datetime,
) -> dict[str, Any]:
    observations = source.get("observations") or []
    stats_obs = select_observation(
        observations, "statistics", cutoff, domain, snapshot_as_of,
    )
    lineup_obs = select_observation(
        observations, "lineups", cutoff, domain, snapshot_as_of,
    )
    player_obs = select_observation(
        observations, "player_stats", cutoff, domain, snapshot_as_of,
    )
    statistics = stats_obs.get("normalized") if stats_obs else None
    lineups = lineup_obs.get("normalized") if lineup_obs else None
    players = player_obs.get("normalized") if player_obs else None
    player_sides = {}
    if lineups and players:
        teams = players.get("teams") or {}
        for side in ("home", "away"):
            provider_team = lineups.get(f"{side}_provider_team_id")
            player_sides[side] = teams.get(str(provider_team))
    return {
        **{key: source[key] for key in (
            "match_id", "kickoff", "home_team_id", "away_team_id",
        )},
        "statistics": statistics if statistics and statistics.get("useful") else None,
        "lineups": lineups if lineups and lineups.get("useful") else None,
        "player_stats_by_side": player_sides,
        "statistics_available_at": stats_obs["fetched_at"] if stats_obs else None,
        "lineup_available_at": lineup_obs["fetched_at"] if lineup_obs else None,
        "player_stats_available_at": player_obs["fetched_at"] if player_obs else None,
    }


def _metric(values: list[Any], expected: int) -> dict[str, Any]:
    present = [numeric(value) for value in values]
    present = [value for value in present if value is not None]
    return {
        "value": mean(present) if present else None,
        "observations": len(present),
        "missing": max(0, expected - len(present)),
    }


def _lineup_stability(rows: list[dict[str, Any]], expected: int) -> dict[str, Any]:
    lineups = [set(row["starter_ids"]) for row in rows if row.get("starter_ids")]
    pairs = [
        len(left & right) / len(left | right)
        for left, right in zip(lineups, lineups[1:]) if left | right
    ]
    return {
        "value": mean(pairs) if pairs else None,
        "observations": len(pairs),
        "missing": max(0, max(0, expected - 1) - len(pairs)),
        "lineup_matches": len(lineups),
    }


def _player_metric(
    rows: list[dict[str, Any]], field: str, expected: int,
) -> dict[str, Any]:
    values = [
        row["player"].get(field) for row in rows
        if isinstance(row.get("player"), dict)
    ]
    result = _metric(values, expected)
    result["minimum_required"] = MIN_PLAYER_MATCHES
    result["sufficient_coverage"] = result["observations"] >= MIN_PLAYER_MATCHES
    if not result["sufficient_coverage"]:
        result["value"] = None
    return result


def window_features(rows: list[dict[str, Any]], window: int) -> dict[str, Any]:
    selected = rows[-window:]
    metrics = {field: _metric([row.get(field) for row in selected], window)
               for field in TEAM_STAT_FIELDS}
    player = {field: _player_metric(selected, field, window) for field in PLAYER_FIELDS}
    availability = [
        dt(value) for row in selected
        for value in (
            row.get("statistics_available_at"), row.get("lineup_available_at"),
            row.get("player_stats_available_at"),
        ) if value
    ]
    return {
        "matches_considered": len(selected),
        "match_ids": [row["match_id"] for row in selected],
        "metrics": metrics,
        "strength": {
            "attacking": {
                field: metrics[field]
                for field in ("xg_for", "shots_for", "shots_on_target_for",
                              "big_chances_for", "touches_penalty_area_for")
            },
            "defensive": {
                field: metrics[field]
                for field in ("xg_against", "shots_against",
                              "shots_on_target_against", "big_chances_against",
                              "touches_penalty_area_against")
            },
        },
        "lineup_stability": _lineup_stability(selected, window),
        "player_aggregates": player,
        "latest_source_kickoff": selected[-1]["kickoff"] if selected else None,
        "latest_available_at": iso(max(availability)) if availability else None,
    }


def team_features(
    history: list[dict[str, Any]], team_id: int, target: dict[str, Any],
    domain: str, snapshot_as_of: datetime,
) -> dict[str, Any]:
    target_kickoff = dt(target["kickoff"])
    cutoff = dt(target["prediction_cutoff"])
    prior = [
        row for row in history
        if dt(row["kickoff"]) + MIN_MATCH_COMPLETION_LAG <= cutoff
        and dt(row["kickoff"]) < target_kickoff
    ]
    materialized = [
        _perspective(materialize_match(row, cutoff, domain, snapshot_as_of), team_id)
        for row in prior
    ]
    result = {
        f"last_{window}": window_features(materialized, window)
        for window in WINDOWS
    }
    by_venue = {}
    for venue in ("HOME", "AWAY"):
        venue_rows = [row for row in materialized if row["venue"] == venue]
        by_venue[venue.lower()] = {
            f"last_{window}": window_features(venue_rows, window)
            for window in (5, 10)
        }
    result["venue_strength"] = by_venue
    return result


def build_indices(sources: list[dict[str, Any]]) -> dict[int, list[dict[str, Any]]]:
    by_team: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in sources:
        by_team[int(row["home_team_id"])].append(row)
        by_team[int(row["away_team_id"])].append(row)
    for rows in by_team.values():
        rows.sort(key=lambda row: (dt(row["kickoff"]), row["match_id"]))
    return dict(by_team)


def _api_team_features(
    api_index: dict[int, list[dict[str, Any]]], team_id: int,
    target: dict[str, Any], domain: str, snapshot_as_of: datetime,
) -> dict[str, Any]:
    return team_features(
        api_index.get(team_id, []), team_id, target, domain, snapshot_as_of,
    )


def build_target(
    target: dict[str, Any], source_index: dict[int, list[dict[str, Any]]],
    api_index: dict[int, list[dict[str, Any]]], domain: str,
    snapshot_as_of: datetime,
) -> dict[str, Any]:
    kickoff, cutoff = dt(target["kickoff"]), dt(target["prediction_cutoff"])
    if cutoff >= kickoff:
        raise ValueError("prediction cutoff must precede kickoff")
    home_id, away_id = int(target["home_team_id"]), int(target["away_team_id"])
    bsd = {
        "home": team_features(
            source_index.get(home_id, []), home_id, target, domain, snapshot_as_of,
        ),
        "away": team_features(
            source_index.get(away_id, []), away_id, target, domain, snapshot_as_of,
        ),
    }
    api = {
        "home": _api_team_features(
            api_index, home_id, target, domain, snapshot_as_of,
        ),
        "away": _api_team_features(
            api_index, away_id, target, domain, snapshot_as_of,
        ),
    }
    used_ids = set()
    for provider in (bsd, api):
        for side in provider.values():
            for window in WINDOWS:
                used_ids.update(side[f"last_{window}"]["match_ids"])
    if target["match_id"] in used_ids:
        raise AssertionError("target match leaked into history")
    return {
        "match_id": target["match_id"], "kickoff": iso(kickoff),
        "prediction_cutoff": iso(cutoff), "target_kind": target["target_kind"],
        "home_team_id": home_id, "away_team_id": away_id,
        "home_team": target.get("home_team"), "away_team": target.get("away_team"),
        "tournament": target.get("tournament"), "domain": domain,
        "prospective_scoring_allowed": domain == OBSERVED,
        "honest_historical_backtest_allowed": domain == OBSERVED,
        "bsd": bsd, "api_football": api,
        "causal_rule": (
            "source.kickoff+3h <= cutoff < target.kickoff and source.fetched_at <= cutoff"
            if domain == OBSERVED else
            "source.kickoff+3h <= cutoff < target.kickoff; availability reconstructed after cutoff"
        ),
    }


def _feature_values(row: dict[str, Any], provider: str) -> Iterable[tuple[str, Any, int]]:
    for side in ("home", "away"):
        team = row[provider][side]
        for window in WINDOWS:
            block = team[f"last_{window}"]
            for field, metric in block["metrics"].items():
                yield f"{side}.last_{window}.{field}", metric["value"], metric["observations"]
            yield (f"{side}.last_{window}.lineup_stability",
                   block["lineup_stability"]["value"],
                   block["lineup_stability"]["observations"])
            for field, metric in block["player_aggregates"].items():
                yield (f"{side}.last_{window}.player_{field}",
                       metric["value"], metric["observations"])
        venue = "home" if side == "home" else "away"
        for window in (5, 10):
            block = team["venue_strength"][venue][f"last_{window}"]
            for field, metric in block["metrics"].items():
                yield f"{side}.venue_last_{window}.{field}", metric["value"], metric["observations"]


def percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round((len(ordered) - 1) * fraction)))
    return ordered[index]


def coverage_report(rows: list[dict[str, Any]]) -> dict[str, Any]:
    report: dict[str, Any] = {}
    for domain in DOMAINS:
        selected = [row for row in rows if row["domain"] == domain]
        provider_counts = {"bsd": Counter(), "api_football": Counter()}
        observations = {"bsd": defaultdict(list), "api_football": defaultdict(list)}
        incremental = Counter()
        closing_matches = set()
        ages = []
        for row in selected:
            cutoff = dt(row["prediction_cutoff"])
            bsd_values = {path: (value, count) for path, value, count in _feature_values(row, "bsd")}
            api_values = {path: (value, count) for path, value, count in _feature_values(row, "api_football")}
            for provider, values in (("bsd", bsd_values), ("api_football", api_values)):
                for path, (value, count) in values.items():
                    provider_counts[provider][path] += int(value is not None)
                    observations[provider][path].append(count)
            for path, (value, _count) in bsd_values.items():
                if value is not None and api_values.get(path, (None, 0))[0] is None:
                    incremental[path] += 1
                    closing_matches.add(row["match_id"])
            for side in ("home", "away"):
                latest = row["bsd"][side]["last_10"].get("latest_available_at")
                if latest and dt(latest) <= cutoff:
                    ages.append((cutoff - dt(latest)).total_seconds() / 3600)
        denominator = len(selected)
        report[domain] = {
            "targets": denominator,
            "prospective_scoring_allowed": domain == OBSERVED,
            "honest_historical_backtest_allowed": domain == OBSERVED,
            "coverage": {
                provider: {
                    path: {
                        "available_targets": count,
                        "coverage_rate": round(count / denominator, 6) if denominator else 0,
                    }
                    for path, count in sorted(counts.items())
                }
                for provider, counts in provider_counts.items()
            },
            "incremental_bsd_over_api_football": dict(sorted(incremental.items())),
            "matches_where_bsd_closes_any_gap": len(closing_matches),
            "history_depth_distribution": {
                provider: {
                    path: dict(sorted(Counter(depths).items()))
                    for path, depths in sorted(fields.items())
                    if path.endswith(("xg_for", "shots_for", "lineup_stability",
                                      "player_weighted_rating"))
                }
                for provider, fields in observations.items()
            },
            "latest_observation_age_hours": {
                "count": len(ages), "median": median(ages) if ages else None,
                "p90": percentile(ages, 0.9), "max": max(ages) if ages else None,
            },
        }
    return report


def has_bsd_feature(row: dict[str, Any]) -> bool:
    return any(value is not None for _path, value, _count in _feature_values(row, "bsd"))


def preview_sample(row: dict[str, Any]) -> dict[str, Any]:
    result = {
        key: row[key] for key in (
            "match_id", "kickoff", "prediction_cutoff", "home_team_id",
            "away_team_id", "home_team", "away_team", "tournament", "domain",
            "prospective_scoring_allowed",
        )
    }
    result["teams"] = {}
    for side in ("home", "away"):
        result["teams"][side] = {}
        for provider in ("bsd", "api_football"):
            block = row[provider][side]["last_5"]
            result["teams"][side][provider] = {
                "history_match_ids": block["match_ids"],
                "latest_source_kickoff": block["latest_source_kickoff"],
                "latest_available_at": block["latest_available_at"],
                "xg_for": block["metrics"]["xg_for"],
                "xg_against": block["metrics"]["xg_against"],
                "shots_for": block["metrics"]["shots_for"],
                "possession_for": block["metrics"]["possession_for"],
                "lineup_stability": block["lineup_stability"],
                "player_weighted_rating": block["player_aggregates"][
                    "weighted_rating"
                ],
            }
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-root", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    args = parser.parse_args()
    input_manifest_path = args.input_root / "snapshot_manifest.json"
    input_manifest = json.loads(input_manifest_path.read_text(encoding="utf-8"))
    snapshot_as_of = dt(input_manifest["as_of"])
    sources = read_jsonl_gz(args.input_root / "source_observations.jsonl.gz")
    api_sources = read_jsonl_gz(args.input_root / "api_observations.jsonl.gz")
    targets = read_jsonl_gz(args.input_root / "targets.jsonl.gz")
    source_index, api_index = build_indices(sources), build_indices(api_sources)
    historical_rows, future_rows = [], []
    for target in targets:
        if target["target_kind"] == "historical_candidate":
            for domain in DOMAINS:
                historical_rows.append(build_target(
                    target, source_index, api_index, domain, snapshot_as_of,
                ))
        elif target["target_kind"] == "future_t24":
            future_rows.append(build_target(
                target, source_index, api_index, OBSERVED, snapshot_as_of,
            ))
    output = args.output_root
    write_jsonl_gz(output / "historical_features.jsonl.gz", historical_rows)
    write_jsonl_gz(output / "future_t24_preview.jsonl.gz", future_rows)
    useful_preview = [row for row in future_rows if has_bsd_feature(row)]
    sample_rows = sorted(
        useful_preview,
        key=lambda row: (row["kickoff"], row["match_id"]),
    )[:20]
    samples = [preview_sample(row) for row in sample_rows]
    atomic_json(output / "future_t24_samples.json", {
        "policy": "OBSERVED_AS_OF only", "total_future_t24_targets": len(future_rows),
        "targets_with_any_bsd_feature": len(useful_preview), "samples": samples,
    })
    combined = historical_rows + future_rows
    report = {
        "schema_version": 1, "analysis_version": VERSION,
        "as_of": iso(snapshot_as_of), "input_manifest_sha256": sha256(
            input_manifest_path.read_bytes()
        ),
        "constraints": {"http_requests": 0, "database_reads": 0,
                        "database_writes": 0, "production_changes": 0,
                        "model_retraining": False},
        "domains": {
            OBSERVED: "eligible for scoring/backtest only when fetched_at <= cutoff",
            RETROSPECTIVE: "research reconstruction; forbidden for scoring and honest backtest",
        },
        "targets": {
            "historical_candidates": len(historical_rows) // 2,
            "future_t24": len(future_rows),
            "future_t24_with_any_bsd_feature": len(useful_preview),
        },
        "coverage": {
            "all_targets": coverage_report(combined),
            "historical_candidates": coverage_report(historical_rows),
            "future_t24": coverage_report(future_rows),
        },
        "missingness_policy": "missing remains null; zero is retained only when observed",
        "player_minimum_match_observations": MIN_PLAYER_MATCHES,
    }
    atomic_json(output / "feature_coverage_report.json", report)
    manifest = {
        "analysis_version": VERSION, "as_of": iso(snapshot_as_of),
        "input_manifest_sha256": report["input_manifest_sha256"], "outputs": {},
        "side_effects": report["constraints"],
    }
    for path in sorted(output.iterdir()):
        if path.name == "reproducibility_manifest.json" or not path.is_file():
            continue
        manifest["outputs"][path.name] = {
            "bytes": path.stat().st_size, "sha256": sha256(path.read_bytes()),
        }
    atomic_json(output / "reproducibility_manifest.json", manifest)
    print(json.dumps({
        "historical_targets": len(historical_rows) // 2,
        "future_t24_targets": len(future_rows),
        "future_with_bsd": len(useful_preview), "http_requests": 0,
        "database_reads": 0, "database_writes": 0,
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
