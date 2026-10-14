"""Read-only inventory of public club pages lacking registered squad lists.

Input: exact site Team IDs/status exported on the *production* VPS using
scripts/export_web_roster_state.py. All RAW inspection happens in the local
database. Never call provider HTTP, change DB, or confuse one-match lineups
with current club registrations.
"""
from __future__ import annotations

import csv
import json
from collections import Counter, defaultdict
from datetime import timedelta
from pathlib import Path

from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q
from django.utils import timezone

from football.models import ExternalTeamId, RawMatchData, Team
from provider_data.models import (
    Provider, ProviderEntityLink, ProviderRawSnapshot,
)
from web.services.team_center import (
    _bsd_registered_squad, _official_registered_squad,
    _pfl_registered_squad,
)

COLUMNS = (
    "priority", "team_id", "club", "url", "active_90d_future_45d",
    "site_registered", "site_registered_count", "site_source",
    "local_registered", "local_source", "local_registered_count",
    "stored_sources", "raw_roster_sources",
    "raw_roster_max_players", "raw_roster_snapshot_ids",
    "matchday_raw_sources", "pfl_native_id", "diagnosis",
)
RAW_SNAPSHOT_LIMIT = 25000
RAW_AGE_DAYS = 180


def _active_roster(team):
    for source, fn in (
        ("pfl_official", _pfl_registered_squad),
        ("bsd_football", _bsd_registered_squad),
        ("api_football", _official_registered_squad),
    ):
        roster = fn(team)
        if roster:
            return source, len(roster)
    return "", 0


def _raw_stored_keys(team):
    raw = team.raw_data if isinstance(team.raw_data, dict) else {}
    out = []
    for label, key in (
        ("pfl_official", "pfl_official_current_squad"),
        ("bsd_football", "bsd_current_squad"),
        ("api_football", "api_football_current_squad"),
    ):
        data = raw.get(key)
        if not isinstance(data, dict):
            continue
        players = data.get("players")
        n = len(players) if isinstance(players, list) else 0
        if data:
            out.append(f"{label}:{n}:{str(data.get('captured_at') or '')[:10]}")
    return out


def _raw_kind(slug, endpoint, collector):
    endpoint = (endpoint or "").lower()
    collector = (collector or "").lower()
    if slug == "pfl_official" and (
            endpoint.startswith("/team/view/") or "pfl_registered_roster" in collector):
        return "pfl_official"
    if slug == "api_football" and (
            "players/squads" in endpoint or "team_squads" in collector):
        return "api_football"
    if slug == "bsd_football" and (
            "bsd_auxiliary_roster_form" in collector
            or "/teams/" in endpoint and (
                "/squad" in endpoint or "/players" in endpoint
            )):
        return "bsd_football"
    return ""


def _parse_saved_roster(snapshot, kind):
    try:
        if kind == "pfl_official":
            from provider_data.management.commands.collect_pfl_team_rosters import (
                parse_official_roster,
            )
            raw = snapshot.payload or {}
            if not isinstance(raw, dict) or not isinstance(raw.get("html"), str):
                return 0
            return len(parse_official_roster(raw["html"]))
        if kind == "api_football":
            from data_collector.management.commands.collect_api_football_team_squads import (
                _project,
            )
            native = str(snapshot.external_team_id)
            if not native.isdecimal():
                return 0
            record = _project(None, int(native), snapshot.payload, snapshot.fetched_at)
            return len(record["players"]) if record else 0
        if kind == "bsd_football":
            from provider_data.management.commands.collect_bsd_auxiliary import (
                squad_from_response,
            )
            record = squad_from_response(
                snapshot.payload,
                team_external_id=snapshot.external_team_id,
                captured_at=snapshot.fetched_at,
            )
            return len(record["players"]) if record else 0
    except (ValueError, TypeError, KeyError, AttributeError, ImportError):
        pass
    return 0


def _classify(site_row, local_roster, stored, raw_evidence, matchday):
    if site_row["registered_count"] > 0:
        return "SITE_REGISTERED", 99
    if local_roster[1] >= 11:
        return "READY_LOCAL_NOT_ON_SITE", 1
    if any(item["players"] >= 11 and item["trusted"] for item in raw_evidence):
        return "FULL_RAW_NEEDS_PROJECTION", 2
    if any(item["players"] >= 11 for item in raw_evidence):
        return "FULL_RAW_IDENTITY_NOT_VERIFIED", 3
    if stored:
        return "STORED_SQUAD_REJECTED_OR_STALE", 4
    if raw_evidence:
        return "ROSTER_RAW_INCOMPLETE_OR_REJECTED", 5
    if matchday:
        return "MATCHDAY_RAW_ONLY_NOT_REGISTERED_ROSTER", 6
    return "NO_CURRENT_ROSTER_RAW_FOUND_180D", 7


def _corroborated_pfl(link):
    from provider_data.management.commands.collect_pfl_team_rosters import (
        corroborated_team,
    )
    return corroborated_team(link.provider, link)


def run_inventory(site_state, *, output_dir, now=None):
    now = now or timezone.now()
    entries = site_state.get("teams")
    if not isinstance(entries, list) or len(entries) > 50000:
        raise ValueError("Invalid site team list")
    ids = [row.get("id") for row in entries if isinstance(row, dict)]
    if any(type(pk) is not int or pk <= 0 for pk in ids):
        raise ValueError("Invalid site team IDs")
    if len(ids) != len(entries) or len(ids) != len(set(ids)):
        raise ValueError("Duplicate/malformed site team IDs")
    site_by_id = {row["id"]: row for row in entries}
    missing_ids = {
        row["id"] for row in entries if row.get("registered_count") == 0
    }
    local = {
        t.pk: t for t in Team.objects.filter(
            pk__in=missing_ids
        ).only("id", "name", "raw_data").iterator(chunk_size=150)
    }
    accepted_raw_ids = defaultdict(set)
    native_map = defaultdict(set)
    pfl_native = defaultdict(list)
    ctype = ContentType.objects.get_for_model(Team)
    qs = ProviderEntityLink.objects.filter(
        canonical_content_type=ctype,
        canonical_object_id__in=missing_ids,
        entity_type="team",
    ).select_related("provider")
    for link in qs.iterator(chunk_size=200):
        key = (link.provider_id, link.external_id)
        native_map[key].add(link.canonical_object_id)
        if link.provider.slug == "pfl_official":
            pfl_native[link.canonical_object_id].append(link.external_id)
        if link.decision == "accepted" and (
            (link.provider.slug == "bsd_football" and link.is_verified)
            or (link.provider.slug == "pfl_official" and
                link.confidence == 1.0 and
                (link.evidence or {}).get("automated_audit") and
                _corroborated_pfl(link))
            or (link.provider.slug not in ("bsd_football", "pfl_official")
                and link.is_verified)
        ):
            accepted_raw_ids[key].add(link.canonical_object_id)

    # API-Football has a first-party strict ExternalTeamId mapping, not
    # necessarily a ProviderEntityLink. Link evidence remains required for
    # unrelated providers.
    provider_lookup = dict(Provider.objects.values_list("slug", "pk"))
    api_id = provider_lookup.get("api_football")
    if api_id:
        for tid, native in ExternalTeamId.objects.filter(
            team_id__in=missing_ids,
            provider="api_football",
        ).values_list("team_id", "external_id").iterator(chunk_size=400):
            key = (api_id, str(native))
            native_map[key].add(tid)
            accepted_raw_ids[key].add(tid)

    keys = {native for _, native in native_map if native}
    snap_choices = defaultdict(list)
    inspected = 0
    scan_limited = False
    if keys:
        qs = (ProviderRawSnapshot.objects.filter(
            capability="player_identity",
            fetched_at__gte=now-timedelta(days=RAW_AGE_DAYS),
            external_team_id__in=keys,
        ).order_by("-fetched_at", "-pk").values_list(
            "pk", "provider_id", "external_team_id", "endpoint",
            "collector_version", "semantic_status",
        ))
        for pk, provider_id, native, endpoint, collector, semantic in qs.iterator(
            chunk_size=500
        ):
            inspected += 1
            if inspected > RAW_SNAPSHOT_LIMIT:
                scan_limited = True
                break
            key = (provider_id, native)
            if key not in native_map:
                continue
            slug = next((k for k,v in provider_lookup.items() if v == provider_id), "")
            kind = _raw_kind(slug, endpoint, collector)
            if not kind:
                continue
            for team_id in native_map[key]:
                choice = snap_choices[team_id, kind]
                if len(choice) < 3:
                    choice.append((pk, key, semantic))

    # Only selected snapshots are read with their JSON bodies, rather than
    # transferring large unrelated provider raw archives into process memory.
    selected = {pk for values in snap_choices.values()
                for pk, _, _ in values}
    snaps = {}
    selected_ids = sorted(selected)
    for i in range(0, len(selected_ids), 200):
        batch = selected_ids[i:i + 200]
        snaps.update(ProviderRawSnapshot.objects.in_bulk(batch))

    evidence = defaultdict(list)
    for (tid, kind), values in snap_choices.items():
        for pk, key, semantic in values:
            snap = snaps.get(pk)
            if snap is None:
                continue
            players = _parse_saved_roster(snap, kind)
            evidence[tid].append({
                "source": kind,
                "players": players,
                "snapshot_id": pk,
                "status": semantic,
                "trusted": tid in accepted_raw_ids[key],
                "external_payload": bool(snap.payload_ref and not snap.payload),
            })

    # These are matchday observations, *not* club registration lists.
    matchday = defaultdict(Counter)
    raw_qs = RawMatchData.objects.filter(
        match__start_timestamp__gte=now - timedelta(days=365),
        data_type__in=("lineups", "players"),
    ).filter(
        Q(match__home_team_id__in=missing_ids)
        | Q(match__away_team_id__in=missing_ids)
    ).values_list(
        "match__home_team_id", "match__away_team_id", "provider", "data_type",
    )
    for home, away, provider, dtype in raw_qs.iterator(chunk_size=1000):
        for tid in (home, away):
            if tid in missing_ids:
                matchday[tid][f"{provider}/{dtype}"] += 1

    all_rows = []
    for site in entries:
        pk = site["id"]
        if pk not in missing_ids:
            continue
        t = local.get(pk)
        local_roster = _active_roster(t) if t is not None else ("", 0)
        stored = _raw_stored_keys(t) if t is not None else []
        raws = evidence[pk]
        by_match = matchday[pk]
        diagnosis, priority = _classify(
            site, local_roster, stored, raws, by_match
        )
        if t is None:
            diagnosis, priority = "LOCAL_CANONICAL_TEAM_MISSING", 0
        elif scan_limited and diagnosis == "NO_CURRENT_ROSTER_RAW_FOUND_180D":
            diagnosis = "RAW_SCAN_INCOMPLETE_RETRY_WITH_TIGHTER_SCOPE"
        record = {
            "priority": priority,
            "team_id": pk,
            "club": site.get("name", ""),
            "url": "https://magicscore.pro" + site.get("url", ""),
            "active_90d_future_45d": bool(site.get("active")),
            "site_registered": False,
            "site_registered_count": 0,
            "site_source": "",
            "local_registered": bool(local_roster[1]),
            "local_source": local_roster[0],
            "local_registered_count": local_roster[1],
            "stored_sources": ";".join(stored),
            "raw_roster_sources": ";".join(sorted({
                f'{v["source"]}:{v["status"]}:'
                f'{v["players"]}:{"verified" if v["trusted"] else "unverified"}'
                f'{":external_payload" if v["external_payload"] else ""}'
                for v in raws
            })),
            "raw_roster_max_players": max(
                (x["players"] for x in raws), default=0
            ),
            "raw_roster_snapshot_ids": ",".join(str(pk) for pk in sorted({
                x["snapshot_id"] for x in raws
            })),
            "matchday_raw_sources": ";".join(
                f"{k}:{n}" for k, n in sorted(by_match.items())
            ),
            "pfl_native_id": ";".join(sorted(set(pfl_native[pk]))),
            "diagnosis": diagnosis,
        }
        all_rows.append(record)

    all_rows.sort(key=lambda row: (
        not row["active_90d_future_45d"], row["priority"],
        row["club"].casefold(), row["team_id"]
    ))
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    subsets = {
        "all_missing": all_rows,
        "active_missing": [r for r in all_rows if r["active_90d_future_45d"]],
        "pfl_missing": [r for r in all_rows if r["pfl_native_id"]],
        "ready_from_raw": [
            r for r in all_rows if r["priority"] in (1, 2, 3, 4)
        ],
    }
    for label, rows in subsets.items():
        path = out_dir / f"{label}.csv"
        with path.open("w", newline="", encoding="utf-8-sig") as fp:
            writer = csv.DictWriter(fp, fieldnames=COLUMNS)
            writer.writeheader()
            writer.writerows(rows)
    summary = {
        "site_teams": len(entries),
        "site_registered": sum(
            int(row.get("registered_count", 0) > 0) for row in entries
        ),
        "missing_registered": len(all_rows),
        "active_missing": len(subsets["active_missing"]),
        "pfl_missing": len(subsets["pfl_missing"]),
        "diagnoses_active": dict(Counter(
            r["diagnosis"] for r in subsets["active_missing"]
        )),
        "diagnoses_pfl": dict(Counter(
            r["diagnosis"] for r in subsets["pfl_missing"]
        )),
        "raw_snapshot_metadata_scanned": inspected,
        "raw_snapshot_scan_capped": scan_limited,
        "output_dir": str(out_dir),
    }
    (out_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return summary


class Command(BaseCommand):
    help = "Inventory missing registered club squads on VPS vs local saved RAW."

    def add_arguments(self, parser):
        parser.add_argument("--site-state", required=True)
        parser.add_argument("--output-dir", required=True)

    def handle(self, *args, **options):
        try:
            data = json.loads(
                Path(options["site_state"]).read_text(encoding="utf-8")
            )
            result = run_inventory(
                data, output_dir=options["output_dir"],
            )
        except (OSError, ValueError, TypeError) as exc:
            raise CommandError("Roster inventory input/error: " + str(exc))
        self.stdout.write(
            "CLUB ROSTER INVENTORY: " + json.dumps(
                result, ensure_ascii=False,
            )
        )
