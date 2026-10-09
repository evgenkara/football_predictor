#!/usr/bin/env python3
"""Read-only overlap audit against local API-Football and Promiedos data."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import unicodedata
from datetime import datetime, timedelta
from pathlib import Path


def name_key(value: str) -> str:
    value = unicodedata.normalize("NFKD", str(value or "").casefold())
    value = "".join(char for char in value if not unicodedata.combining(char))
    tokens = re.sub(r"[^a-z0-9]+", " ", value).split()
    ignored = {"fc", "cf", "cd", "ud", "ac", "sc", "afc", "club", "de"}
    return " ".join(token for token in tokens if token not in ignored)


def parse_datetime(value: str):
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def load_index(root: Path, provider: str) -> list[dict]:
    return json.loads((root / provider / "fixture_index.json").read_text(encoding="utf-8"))


def detail_ids(root: Path, provider: str) -> set[str]:
    values = set()
    for line in (root / provider / "request_ledger.ndjson").read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        if (
            record.get("external_match_id")
            and record["capability"] not in {"fixtures", "quota_probe"}
            and record.get("http_status") == 200
        ):
            values.add(str(record["external_match_id"]))
    return values


def api_rows(payload):
    if isinstance(payload, list):
        return payload
    if not isinstance(payload, dict):
        return []
    for key in ("response", "data", "results"):
        value = payload.get(key)
        if isinstance(value, list):
            return value
    return []


def api_quality(data_type: str, payload) -> bool:
    rows = [row for row in api_rows(payload) if isinstance(row, dict)]
    if data_type == "statistics":
        return len(rows) >= 2 and any(row.get("statistics") for row in rows)
    if data_type == "lineups":
        return len(rows) >= 2 and all(
            (row.get("startXI") or row.get("startingLineups") or row.get("lineup"))
            for row in rows[:2]
        )
    if data_type in {"event", "players"}:
        return bool(rows)
    return bool(rows)


def provider_quality_ids(root: Path, provider: str) -> dict[str, set[str]]:
    result: dict[str, set[str]] = {
        "statistics": set(), "lineups": set(), "events": set(), "players": set(), "xg": set()
    }
    ledger = root / provider / "request_ledger.ndjson"
    for line in ledger.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        external_id = str(record.get("external_match_id") or "")
        capability = record.get("capability")
        if not external_id or record.get("http_status") != 200:
            continue
        try:
            payload = json.loads(Path(record["raw_path"]).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        value = payload.get("data") if isinstance(payload, dict) and "data" in payload else payload
        if provider == "highlightly":
            if capability == "statistics" and isinstance(value, list):
                if len(value) >= 2 and any((row.get("statistics") or []) for row in value if isinstance(row, dict)):
                    result["statistics"].add(external_id)
            elif capability == "lineups" and isinstance(value, dict):
                home = (value.get("homeTeam") or {}).get("initialLineup") or []
                away = (value.get("awayTeam") or {}).get("initialLineup") or []
                if home and away:
                    result["lineups"].add(external_id)
            elif capability == "player_box_score" and isinstance(value, list):
                players = [player for team in value if isinstance(team, dict) for player in (team.get("players") or [])]
                if players:
                    result["players"].add(external_id)
                if any(
                    stat not in (None, "", "null")
                    for player in players if isinstance(player, dict)
                    for key, stat in (player.get("statistics") or {}).items()
                    if str(key).startswith(("expectedGoals", "expectedAssists"))
                ):
                    result["xg"].add(external_id)
            elif capability == "detail" and isinstance(value, list) and value:
                if isinstance(value[0], dict) and value[0].get("events"):
                    result["events"].add(external_id)
        else:
            if capability == "statistics" and isinstance(value, dict):
                if ((value.get("match") or {}).get("fullTime") or []):
                    result["statistics"].add(external_id)
            elif capability == "lineups" and isinstance(value, dict):
                home = (value.get("home") or {}).get("startingLineups") or []
                away = (value.get("away") or {}).get("startingLineups") or []
                if home and away:
                    result["lineups"].add(external_id)
            elif capability == "events" and isinstance(value, list) and value:
                result["events"].add(external_id)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("campaign_root", type=Path)
    parser.add_argument("--project-root", type=Path, default=Path("/data/projects/football_predictor"))
    args = parser.parse_args()

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    os.environ["PGOPTIONS"] = "-c default_transaction_read_only=on"
    sys.dont_write_bytecode = True
    os.chdir(args.project_root)
    sys.path.insert(0, str(args.project_root))

    import django

    django.setup()
    from django.db.models import Q
    from football.models import ExternalMatchId, Match, MatchStatistics, RawMatchData
    from provider_data.models import (
        ProviderMatchLineupObservation,
        ProviderMatchLink,
        ProviderMatchStatisticsObservation,
        ProviderRawSnapshot,
    )

    goal_index = load_index(args.campaign_root, "goal_api")
    highlightly_index = load_index(args.campaign_root, "highlightly")
    goal_detail_ids = detail_ids(args.campaign_root, "goal_api")
    highlightly_detail_ids = detail_ids(args.campaign_root, "highlightly")

    goal_api_to_external = {
        str(item["api_football_id_hint"]): item
        for item in goal_index
        if item.get("api_football_id_hint")
    }
    api_links = {
        external_id: match_id
        for external_id, match_id in ExternalMatchId.objects.filter(
            provider="api_football",
            external_id__in=list(goal_api_to_external),
        ).values_list("external_id", "match_id")
    }
    goal_internal_to_match = {
        item["external_match_id"]: api_links.get(str(item.get("api_football_id_hint") or ""))
        for item in goal_index
    }

    # Highlightly has no shared API-Football id.  Only the 22 enriched campaign
    # matches are conservatively reconciled offline by kickoff and normalized
    # ordered team names.  No identity row is created.
    target_rows = [
        item for item in highlightly_index if item["external_match_id"] in highlightly_detail_ids
    ]
    query = Q(pk__in=[])
    for item in target_rows:
        kickoff = parse_datetime(item.get("kickoff", ""))
        if kickoff:
            query |= Q(start_timestamp__gte=kickoff - timedelta(minutes=10), start_timestamp__lte=kickoff + timedelta(minutes=10))
    candidates = list(
        Match.objects.filter(query).select_related("home_team", "away_team").only(
            "id", "start_timestamp", "home_team__name", "away_team__name"
        )
    )
    by_time: dict[str, list] = {}
    for match in candidates:
        by_time.setdefault(match.start_timestamp.isoformat(), []).append(match)

    highlightly_to_match: dict[str, int] = {}
    for item in target_rows:
        kickoff = parse_datetime(item.get("kickoff", ""))
        if not kickoff:
            continue
        home = name_key(item.get("home", ""))
        away = name_key(item.get("away", ""))
        possible = [
            match
            for match in candidates
            if abs((match.start_timestamp - kickoff).total_seconds()) <= 600
            and name_key(match.home_team.name) == home
            and name_key(match.away_team.name) == away
        ]
        if len(possible) == 1:
            highlightly_to_match[item["external_match_id"]] = possible[0].id

    request_counts = {
        provider: sum(1 for line in (args.campaign_root / provider / "request_ledger.ndjson").read_text(encoding="utf-8").splitlines() if line)
        for provider in ("highlightly", "goal_api")
    }
    provider_quality = {
        provider: provider_quality_ids(args.campaign_root, provider)
        for provider in ("highlightly", "goal_api")
    }

    def provider_metrics(provider: str, mapping: dict[str, int | None], ids: set[str]) -> dict:
        mapped = {external: match for external, match in mapping.items() if match and external in ids}
        match_ids = set(mapped.values())
        raw_types: dict[str, set[int]] = {}
        raw_quality: dict[str, set[int]] = {}
        for data_type in ("statistics", "lineups", "event", "players"):
            payloads = list(
                RawMatchData.objects.filter(provider="api_football", data_type=data_type, match_id__in=match_ids)
                .values_list("match_id", "data")
            )
            raw_types[data_type] = {match_id for match_id, _payload in payloads}
            raw_quality[data_type] = {
                match_id for match_id, payload in payloads if api_quality(data_type, payload)
            }
        normalized_stats = set(
            MatchStatistics.objects.filter(provider="api_football", match_id__in=match_ids).values_list("match_id", flat=True)
        )
        xg = set(
            MatchStatistics.objects.filter(provider="api_football", match_id__in=match_ids)
            .filter(Q(home_xg__isnull=False) | Q(away_xg__isnull=False))
            .values_list("match_id", flat=True)
        )
        promiedos = set(
            ProviderMatchLink.objects.filter(provider__slug="promiedos", match_id__in=match_ids).values_list("match_id", flat=True)
        )
        source_quality = provider_quality[provider]
        mapped_source_quality = {
            capability: {
                mapping[external]
                for external in external_ids
                if external in mapping and mapping[external]
            }
            for capability, external_ids in source_quality.items()
        }
        additions = {
            "statistics": mapped_source_quality["statistics"] - raw_quality["statistics"],
            "lineups": mapped_source_quality["lineups"] - raw_quality["lineups"],
            "events": mapped_source_quality["events"] - raw_quality["event"],
            "players": mapped_source_quality["players"] - raw_quality["players"],
            "xg": mapped_source_quality["xg"] - xg,
        }
        useful_increment = set().union(*additions.values())
        return {
            "provider": provider,
            "detail_external_matches": len(ids),
            "conservatively_mapped_to_canonical": len(mapped),
            "canonical_unique_matches": len(match_ids),
            "api_football_fixture_overlap": len(match_ids),
            "api_football_raw_statistics": len(raw_types["statistics"]),
            "api_football_normalized_statistics": len(normalized_stats),
            "api_football_xg": len(xg),
            "api_football_raw_lineups": len(raw_types["lineups"]),
            "api_football_raw_events": len(raw_types["event"]),
            "api_football_raw_players": len(raw_types["players"]),
            "api_football_quality_statistics": len(raw_quality["statistics"]),
            "api_football_quality_lineups": len(raw_quality["lineups"]),
            "api_football_quality_events": len(raw_quality["event"]),
            "api_football_quality_players": len(raw_quality["players"]),
            "promiedos_match_overlap": len(promiedos),
            "provider_quality_statistics": len(mapped_source_quality["statistics"]),
            "provider_quality_lineups": len(mapped_source_quality["lineups"]),
            "provider_quality_events": len(mapped_source_quality["events"]),
            "provider_quality_players": len(mapped_source_quality["players"]),
            "provider_nonnull_xg": len(mapped_source_quality["xg"]),
            "additional_quality_statistics_vs_api_football": len(additions["statistics"]),
            "additional_quality_lineups_vs_api_football": len(additions["lineups"]),
            "additional_quality_events_vs_api_football": len(additions["events"]),
            "additional_quality_players_vs_api_football": len(additions["players"]),
            "additional_xg_vs_api_football": len(additions["xg"]),
            "useful_increment_matches": len(useful_increment),
            "useful_increment_matches_per_100_requests": round(
                100 * len(useful_increment) / request_counts[provider], 2
            ),
            "mapped_match_ids": sorted(match_ids),
        }

    all_goal_match_ids = {value for value in goal_internal_to_match.values() if value}
    report = {
        "generated_at": datetime.now().astimezone().isoformat(),
        "mode": "read_only; no identities created",
        "baseline": {
            "canonical_matches": Match.objects.count(),
            "api_football_external_matches": ExternalMatchId.objects.filter(provider="api_football").count(),
            "api_football_normalized_statistics": MatchStatistics.objects.filter(provider="api_football").count(),
            "api_football_xg": MatchStatistics.objects.filter(provider="api_football")
            .filter(Q(home_xg__isnull=False) | Q(away_xg__isnull=False)).count(),
            "promiedos_raw_snapshots": ProviderRawSnapshot.objects.filter(provider__slug="promiedos").count(),
            "promiedos_match_links": ProviderMatchLink.objects.filter(provider__slug="promiedos").count(),
            "goal_existing_raw_snapshots": ProviderRawSnapshot.objects.filter(provider__slug="goal_api").count(),
            "goal_existing_statistics": ProviderMatchStatisticsObservation.objects.filter(provider__slug="goal_api").count(),
            "goal_existing_lineups": ProviderMatchLineupObservation.objects.filter(provider__slug="goal_api").count(),
        },
        "goal_api_fixture_universe": {
            "fixture_rows": len(goal_index),
            "shared_id_matches_in_api_football": len(all_goal_match_ids),
            "shared_id_not_in_api_football": len(goal_index) - len(all_goal_match_ids),
            "missing_shared_id_examples": [
                item for item in goal_index
                if str(item.get("api_football_id_hint") or "") not in api_links
            ][:20],
        },
        "providers": [
            provider_metrics("highlightly", highlightly_to_match, highlightly_detail_ids),
            provider_metrics("goal_api", goal_internal_to_match, goal_detail_ids),
        ],
    }
    output = args.campaign_root / "local_overlap.json"
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
