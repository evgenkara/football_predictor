#!/usr/bin/env python3
"""Summarize a saved daily provider campaign without network access."""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


DATE_KEYS = ("kickoffUtc", "date", "matchDate", "startDate", "kickoff", "startTime")


def atomic_json(path: Path, value: Any) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None


def data(payload: Any) -> Any:
    if isinstance(payload, dict) and "data" in payload:
        return payload.get("data")
    return payload


def nonempty(payload: Any) -> bool:
    value = data(payload)
    if value is None:
        return False
    if isinstance(value, (str, list, dict)):
        return bool(value)
    return True


def walk(value: Any):
    yield value
    if isinstance(value, dict):
        for key, child in value.items():
            yield key
            yield from walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from walk(child)


def contains_xg(value: Any) -> bool:
    return any(
        isinstance(item, str)
        and re.search(r"(^|[^a-z])(xg|xa|expected.?goals?|expected.?assists?)([^a-z]|$)", item, re.I)
        for item in walk(value)
    )


def fixture_rows(payload: Any) -> list[dict[str, Any]]:
    value = data(payload)
    if isinstance(value, list):
        return [row for row in value if isinstance(row, dict)]
    return []


def first(row: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        value = row.get(key)
        if value not in (None, ""):
            return value
    return None


def side_name(row: dict[str, Any], side: str) -> str:
    for key in (f"{side}Team", f"team{side.title()}", side):
        value = row.get(key)
        if isinstance(value, dict):
            name = first(value, "name", "teamName", "shortName")
            if name:
                return str(name)
        elif value:
            return str(value)
    return str(first(row, f"{side}TeamName", f"match_{side}team_name") or "")


def fixture_id(row: dict[str, Any]) -> str:
    return str(first(row, "id", "fixtureId", "matchId") or "")


def fixture_api_id(row: dict[str, Any]) -> str:
    return str(first(row, "apiId", "fixtureApiId") or "")


def kickoff(row: dict[str, Any]) -> str:
    for key in DATE_KEYS:
        value = row.get(key)
        if value:
            return str(value)
    return ""


def count_named_objects(payload: Any) -> int:
    count = 0
    for value in walk(data(payload)):
        if isinstance(value, dict) and any(value.get(key) for key in ("player", "playerName", "lineupPlayer", "name")):
            count += 1
    return count


def nonnull_xg(value: Any) -> bool:
    if isinstance(value, dict):
        for key, child in value.items():
            if re.search(r"^(xg|xa|expected.?goals?|expected.?assists?)", str(key), re.I):
                if child not in (None, "", "null"):
                    return True
            if nonnull_xg(child):
                return True
    elif isinstance(value, list):
        return any(nonnull_xg(child) for child in value)
    return False


def quality(provider: str, capability: str, payload: Any) -> dict[str, Any]:
    value = data(payload)
    result: dict[str, Any] = {"usable": False, "nonnull_xg": nonnull_xg(value)}
    if provider == "highlightly":
        if capability == "statistics" and isinstance(value, list):
            counts = [len(row.get("statistics") or []) for row in value if isinstance(row, dict)]
            result.update(stat_rows=sum(counts), usable=len(counts) >= 2 and sum(counts) > 0)
        elif capability == "lineups" and isinstance(value, dict):
            home = value.get("homeTeam") or {}
            away = value.get("awayTeam") or {}
            home_count = len(home.get("initialLineup") or [])
            away_count = len(away.get("initialLineup") or [])
            result.update(
                home_starters=home_count,
                away_starters=away_count,
                full_xi=home_count >= 11 and away_count >= 11,
                usable=home_count > 0 and away_count > 0,
            )
        elif capability == "player_box_score" and isinstance(value, list):
            player_count = sum(len(row.get("players") or []) for row in value if isinstance(row, dict))
            result.update(player_rows=player_count, usable=player_count > 0)
        elif capability == "detail" and isinstance(value, list) and value:
            row = value[0] if isinstance(value[0], dict) else {}
            result.update(
                events=bool(row.get("events")),
                predictions=bool(row.get("predictions")),
                forecast=bool(row.get("forecast")),
                momentum=bool(row.get("momentum")),
                usable=bool(row),
            )
        else:
            result["usable"] = nonempty(payload)
    else:
        if capability == "statistics" and isinstance(value, dict):
            match = value.get("match") or {}
            full_time = match.get("fullTime") or []
            players = value.get("players") or {}
            player_rows = sum(len(players.get(side) or []) for side in ("home", "away"))
            result.update(stat_rows=len(full_time), player_rows=player_rows, usable=bool(full_time))
        elif capability == "lineups" and isinstance(value, dict):
            home = value.get("home") or {}
            away = value.get("away") or {}
            home_count = len(home.get("startingLineups") or [])
            away_count = len(away.get("startingLineups") or [])
            result.update(
                home_starters=home_count,
                away_starters=away_count,
                full_xi=home_count >= 11 and away_count >= 11,
                usable=home_count > 0 and away_count > 0,
            )
        elif capability == "events" and isinstance(value, list):
            result.update(event_rows=len(value), usable=bool(value))
        else:
            result["usable"] = nonempty(payload)
    return result


def analyze_provider(provider_dir: Path) -> dict[str, Any]:
    records = [
        json.loads(line)
        for line in (provider_dir / "request_ledger.ndjson").read_text(encoding="utf-8").splitlines()
        if line
    ]
    checkpoint = read_json(provider_dir / "checkpoint.json") or {}
    by_capability: dict[str, dict[str, Any]] = {}
    match_index: dict[str, dict[str, Any]] = {}
    tournament_ids: set[str] = set()
    years: list[int] = []
    examples: dict[str, str] = {}

    grouped: dict[str, list[tuple[dict[str, Any], Any]]] = defaultdict(list)
    for record in records:
        payload = read_json(Path(record["raw_path"]))
        grouped[record["capability"]].append((record, payload))
        if record.get("external_tournament_id"):
            tournament_ids.add(str(record["external_tournament_id"]))

        if record["capability"] == "fixtures" and record["http_status"] == 200:
            for row in fixture_rows(payload):
                external_id = fixture_id(row)
                if not external_id:
                    continue
                date = kickoff(row)
                year_match = re.search(r"(?:19|20)\d{2}", date)
                if year_match:
                    years.append(int(year_match.group(0)))
                match_index.setdefault(
                    external_id,
                    {
                        "external_match_id": external_id,
                        "api_football_id_hint": fixture_api_id(row),
                        "kickoff": date,
                        "home": side_name(row, "home"),
                        "away": side_name(row, "away"),
                        "external_tournament_id": str(record.get("external_tournament_id") or ""),
                    },
                )

    for capability, values in sorted(grouped.items()):
        success = [(record, payload) for record, payload in values if record["http_status"] == 200]
        present = [(record, payload) for record, payload in success if nonempty(payload)]
        xg = [(record, payload) for record, payload in present if contains_xg(payload)]
        quality_rows = [quality(str(checkpoint.get("provider")), capability, payload) for _record, payload in success]
        named_objects = [count_named_objects(payload) for _record, payload in present]
        if present:
            examples[capability] = present[0][0]["raw_path"]
        by_capability[capability] = {
            "requests": len(values),
            "http_200": len(success),
            "nonempty": len(present),
            "nonempty_rate": round(len(present) / len(values), 4) if values else 0,
            "contains_xg": len(xg),
            "nonnull_xg": sum(bool(item.get("nonnull_xg")) for item in quality_rows),
            "quality_usable": sum(bool(item.get("usable")) for item in quality_rows),
            "full_xi": sum(bool(item.get("full_xi")) for item in quality_rows),
            "rows_total": sum(
                int(item.get("stat_rows", 0))
                + int(item.get("player_rows", 0))
                + int(item.get("event_rows", 0))
                for item in quality_rows
            ),
            "median_named_objects": (
                sorted(named_objects)[len(named_objects) // 2] if named_objects else 0
            ),
            "statuses": dict(sorted(Counter(str(record["http_status"]) for record, _ in values).items())),
        }

    detail_match_ids = {
        str(record.get("external_match_id"))
        for record in records
        if record.get("external_match_id") and record["http_status"] == 200 and record["capability"] != "fixtures"
    }
    usable_match_ids = {
        str(record.get("external_match_id"))
        for record, payload in (
            item for values in grouped.values() for item in values
        )
        if record.get("external_match_id")
        and record["http_status"] == 200
        and record["capability"] not in {"fixtures", "quota_probe"}
        and nonempty(payload)
    }
    report = {
        "provider": checkpoint.get("provider"),
        "generated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "requests_used": len(records),
        "quota_limit": checkpoint.get("quota_limit"),
        "quota_remaining": checkpoint.get("quota_remaining"),
        "quota_reset": checkpoint.get("quota_reset"),
        "halted_reason": checkpoint.get("halted_reason"),
        "http_statuses": dict(sorted(Counter(str(record["http_status"]) for record in records).items())),
        "unique_fixture_rows": len(match_index),
        "unique_detail_matches": len(detail_match_ids),
        "unique_usable_detail_matches": len(usable_match_ids),
        "unique_tournaments": len(tournament_ids),
        "earliest_fixture_year": min(years) if years else None,
        "latest_fixture_year": max(years) if years else None,
        "capabilities": by_capability,
        "raw_examples": examples,
        "usable_matches_per_100_requests": round(100 * len(usable_match_ids) / len(records), 2) if records else 0,
    }
    atomic_json(provider_dir / "coverage_summary.json", report)
    atomic_json(provider_dir / "fixture_index.json", list(match_index.values()))
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("campaign_root", type=Path)
    args = parser.parse_args()
    reports = []
    for provider in ("highlightly", "goal_api"):
        provider_dir = args.campaign_root / provider
        if provider_dir.exists():
            reports.append(analyze_provider(provider_dir))
    atomic_json(args.campaign_root / "coverage_matrix.json", reports)
    print(json.dumps(reports, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
