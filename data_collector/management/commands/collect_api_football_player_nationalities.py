"""Fill citizenship of already verified squad player IDs; zero HTTP by default.

Modes:
  team: /players?team=...&season=...&page=... (20 players/page)
  profile: /players/profiles?player=... (missing IDs only)

Every request shares the API-Football match_center quota ledger; low daily
cap and persistent ProviderFetchRun scopes also protect across invocations.
Never changes squad observation time or any prediction/model data.
"""
from __future__ import annotations

import hashlib
import json
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from data_collector.api_football.client import ApiFootballClient
from data_collector.api_football.quota import QuotaPaused
from data_collector.management.commands.collect_api_football_team_squads import (
    configure_quota,
)
from football.models import ExternalTeamId, Match, RawMatchData, Team
from provider_data.models import Provider, ProviderFetchRun, ProviderRawSnapshot
from web.services.player_nationality import country_code


DAILY_CAP = 30
ATTEMPT_COOLDOWN = timedelta(days=14)
SQUAD_FRESHNESS = timedelta(days=35)


def _candidates(now):
    """Verified API-Football players, including clubs lacking a full squad.

    A native player ID is accepted ONLY inside a first-party API lineup whose
    team.id matches the canonical ExternalTeamId for that exact match side.
    No name matching or mixing external provider namespaces.
    """
    native_links = list(ExternalTeamId.objects.filter(
        provider="api_football",
    ).select_related("team").order_by("team_id"))
    by_team = {link.team_id: link for link in native_links
               if str(link.external_id).isdigit()}
    missing_by_team = {}

    # Registered squad players (the original supported path).
    for team_id, link in by_team.items():
        native = str(link.external_id)
        data = (link.team.raw_data or {}).get("api_football_current_squad") or {}
        if str(data.get("team_api_id") or "") != native:
            continue
        try:
            stamp = timezone.datetime.fromisoformat(str(data["captured_at"]))
        except (ValueError, TypeError, KeyError):
            continue
        if timezone.is_naive(stamp) or not now - SQUAD_FRESHNESS <= stamp <= now:
            continue
        players = data.get("players")
        if not isinstance(players, list) or len(players) < 11:
            continue
        missing_by_team[team_id] = {
            str(p["id"]) for p in players if isinstance(p, dict)
            and str(p.get("id") or "").isdigit()
            and not country_code(p.get("nationality"))
        }

    # Matchday players are the important missing coverage: this path works
    # even for all Bundesliga teams that have no registered /players/squads.
    available_ids = set(by_team)
    fixture_rows = Match.objects.filter(
        start_timestamp__gte=now - timedelta(days=30),
        start_timestamp__lte=now + timedelta(days=14),
    ).values_list("pk", "home_team_id", "away_team_id")
    fixture_teams = {
        pk: (home, away) for pk, home, away in fixture_rows.iterator(chunk_size=500)
        if home in available_ids or away in available_ids
    }
    raw_rows = RawMatchData.objects.filter(
        match_id__in=fixture_teams,
        provider="api_football",
        data_type="lineups",
    ).order_by("-fetched_at", "-pk").values_list("match_id", "data")[:6000]
    for match_id, payload in raw_rows.iterator(chunk_size=50):
        lineups = payload.get("response") if isinstance(payload, dict) else None
        if not isinstance(lineups, list):
            continue
        for row in lineups:
            if not isinstance(row, dict) or not isinstance(row.get("team"), dict):
                continue
            provider_team = str(row["team"].get("id") or "")
            for team_id in fixture_teams[match_id]:
                link = by_team.get(team_id)
                if link is None or str(link.external_id) != provider_team:
                    continue
                raw = link.team.raw_data or {}
                stored = raw.get("api_football_player_nationalities") or {}
                codes = (
                    stored.get("players") or {}
                    if str(stored.get("team_api_id") or "") == provider_team
                    else {}
                )
                missing = missing_by_team.setdefault(team_id, set())
                for field in ("startXI", "substitutes"):
                    for item in row.get(field) or []:
                        player = item.get("player") if isinstance(item, dict) else None
                        if not isinstance(player, dict):
                            continue
                        pid = str(player.get("id") or "")
                        if pid.isdigit() and not country_code(
                            player.get("nationality") or codes.get(pid)
                        ):
                            missing.add(pid)

    result = []
    for team_id, missing in missing_by_team.items():
        if missing:
            link = by_team[team_id]
            result.append((
                len(missing), team_id, str(link.external_id),
                sorted(missing, key=int),
            ))
    return sorted(result, key=lambda row: (-row[0], row[1]))

def _parse(payload, *, mode, native, requested_player=None):
    if not isinstance(payload, dict) or payload.get("errors"):
        return {}, 0, 0
    rows = payload.get("response")
    if not isinstance(rows, list):
        return {}, 0, 0
    found = {}
    for row in rows:
        player = row.get("player") if isinstance(row, dict) else None
        if not isinstance(player, dict):
            continue
        pid = str(player.get("id") or "")
        if not pid.isdigit() or (requested_player is not None and pid != str(requested_player)):
            continue
        if mode == "team":
            stats = row.get("statistics")
            if not isinstance(stats, list) or not any(
                isinstance(stat, dict)
                and isinstance(stat.get("team"), dict)
                and str(stat["team"].get("id")) == native
                for stat in stats
            ):
                continue
        code = country_code(player.get("nationality"))
        if code:
            found[pid] = code
    paging = payload.get("paging")
    total = paging.get("total", 1) if isinstance(paging, dict) else 1
    try:
        total = max(1, min(20, int(total)))
    except (TypeError, ValueError):
        total = 1
    return found, total, len(rows)


def _save_player_codes(team_id, native, found):
    if not found:
        return 0
    with transaction.atomic():
        if not ExternalTeamId.objects.filter(
            team_id=team_id, provider="api_football", external_id=native,
        ).exists():
            return 0
        team = Team.objects.select_for_update().get(pk=team_id)
        raw = dict(team.raw_data or {})
        squad = raw.get("api_football_current_squad")
        if not isinstance(squad, dict) or str(squad.get("team_api_id")) != native:
            return 0
        old_players = squad.get("players")
        if not isinstance(old_players, list):
            return 0
        updated, clean = 0, []
        for player in old_players:
            if not isinstance(player, dict):
                clean.append(player)
                continue
            item = dict(player)
            pid = str(item.get("id") or "")
            if pid in found and not country_code(item.get("nationality")):
                item["nationality"] = found[pid]
                updated += 1
            clean.append(item)
        if updated:
            newer = dict(squad)
            newer["players"] = clean
            raw["api_football_current_squad"] = newer
            team.raw_data = raw
            team.save(update_fields=["raw_data"])
        return updated


def _replay_saved_raw(provider, now):
    """Recover nationalities from our already paid API-Football observations."""
    updated = 0
    # Team.raw_data's complete squads are the only place this routine writes.
    # Match-only players are carried directly from saved RAW by Product Sync,
    # so avoid O(active_clubs × provider snapshots) no-op SQL queries.
    candidates = _candidates(now)
    ids = {team_id for _, team_id, _, _ in candidates}
    squad_teams = {
        pk for pk, raw in Team.objects.filter(pk__in=ids).values_list(
            "pk", "raw_data"
        )
        if isinstance(raw, dict)
        and isinstance(
            (raw.get("api_football_current_squad") or {}).get("players"), list
        )
    }
    for _count, team_id, native, missing in candidates:
        if team_id not in squad_teams:
            continue
        codes = {}
        for payload in ProviderRawSnapshot.objects.filter(
            provider=provider, endpoint="/players",
            external_team_id=native, semantic_status="success",
            fetched_at__gte=now - timedelta(days=365),
        ).order_by("-fetched_at", "-pk").values_list("payload", flat=True)[:120].iterator(
            chunk_size=20
        ):
            found, _total, _n = _parse(payload, mode="team", native=native)
            for pid in missing:
                if pid in found:
                    codes.setdefault(pid, found[pid])
        for payload in ProviderRawSnapshot.objects.filter(
            provider=provider, endpoint="/players/profiles",
            external_player_id__in=missing, semantic_status="success",
            fetched_at__gte=now - timedelta(days=365),
        ).order_by("-fetched_at", "-pk").values_list("payload", flat=True)[:200].iterator(
            chunk_size=20
        ):
            found, _total, _n = _parse(payload, mode="profile", native=native)
            for pid in missing:
                if pid in found:
                    codes.setdefault(pid, found[pid])
        updated += _save_player_codes(team_id, native, codes)
    return updated


def collect(*, apply=False, max_requests=8, mode="auto", season=2026):
    if mode not in ("auto", "team", "profile"):
        raise ValueError("Unsupported mode")
    if not 0 <= max_requests <= 30:
        raise ValueError("max_requests must be between 0 and 30")
    if not 2020 <= season <= 2100:
        raise ValueError("Invalid season")
    # One opt-in invocation first uses 20-player team pages, then spends
    # only the remaining explicit budget on missing player profiles.
    if mode == "auto" and apply and max_requests:
        bulk = collect(apply=True, max_requests=max_requests, mode="team",
                       season=season)
        remaining = max(0, max_requests - bulk["attempted"])
        if remaining and bulk.get("status") not in (
            "QUOTA_PAUSED", "DAILY_CAP", "KEY_MISSING", "PROVIDER_UNAVAILABLE",
        ):
            detail = collect(apply=True, max_requests=remaining,
                             mode="profile", season=season)
            return {
                "mode": "auto",
                "http": bulk["http"] + detail["http"],
                "attempted": bulk["attempted"] + detail["attempted"],
                "players_updated": bulk["players_updated"] + detail["players_updated"],
                "profiles_with_nationality": (
                    bulk["profiles_with_nationality"]
                    + detail["profiles_with_nationality"]
                ),
                "bulk": bulk, "profiles": detail,
            }
        return dict(bulk, mode="auto")
    if mode == "auto":
        mode = "team"
    now = timezone.now()
    candidates = _candidates(now)
    status = {"mode": mode, "teams_missing": len(candidates),
              "missing_players": sum(n for n, *_ in candidates),
              "attempted": 0, "http": 0, "players_updated": 0,
              "profiles_with_nationality": 0, "raw_recovered": 0}
    if not apply:
        return status
    saved_provider = Provider.objects.filter(slug="api_football").first()
    if saved_provider is not None:
        recovered = _replay_saved_raw(saved_provider, now)
        status["raw_recovered"] = recovered
        status["players_updated"] += recovered
        candidates = _candidates(now)
        status["teams_missing"] = len(candidates)
        status["missing_players"] = sum(n for n, *_ in candidates)
    if not max_requests:
        return dict(status, status="RAW_REPLAY_ONLY")
    if not candidates:
        return dict(status, status="FULLY_RESOLVED")
    gate = configure_quota()
    if gate != "READY":
        return dict(status, status=gate)
    provider = Provider.objects.filter(slug="api_football", is_enabled=True).first()
    if provider is None:
        return dict(status, status="PROVIDER_UNAVAILABLE")
    recent = ProviderFetchRun.objects.filter(
        provider=provider, scope_key__startswith="nationality:",
        started_at__gte=now - ATTEMPT_COOLDOWN,
    )
    # No-HTTP quota pauses are not a completed player/season observation.
    cooldown = recent.exclude(status="failed", request_count=0)
    completed = set(cooldown.values_list("scope_key", flat=True))
    today = ProviderFetchRun.objects.filter(
        provider=provider, scope_key__startswith="nationality:",
        started_at__gte=now - timedelta(hours=24),
    ).count()
    budget = min(max_requests, max(0, DAILY_CAP - today))
    if not budget:
        return dict(status, status="DAILY_CAP")
    client = ApiFootballClient(max_retries=0)
    try:
        if client.quota is None or client.quota.consumer != "match_center":
            raise RuntimeError("Unmetered API-Football request refused")
        for _missing_count, team_id, native, missing in candidates:
            if status["attempted"] >= budget:
                break
            requests = []
            if mode == "team":
                # Per-team 20-result pagination, bounded to 5 pages.
                requests = [(
                    f"nationality:team:{native}:{season}:{page}",
                    "players",
                    {"team": int(native), "season": season, "page": page},
                    None,
                    page,
                ) for page in range(1, 6)]
            else:
                requests = [(
                    f"nationality:profile:{pid}",
                    "players/profiles",
                    {"player": int(pid)},
                    pid,
                    1,
                ) for pid in missing]
            known_total = 5
            if mode == "team":
                # Existing enrich:players receipts are the same paid API page.
                saved_first = ProviderRawSnapshot.objects.filter(
                    provider=provider,
                    request_key__in=(
                        f"nationality:team:{native}:{season}:1",
                        f"enrich:players:{native}:{season}:p1",
                    ),
                    endpoint="/players",
                ).order_by("-fetched_at", "-pk").values_list("payload", flat=True).first()
                if isinstance(saved_first, dict):
                    _saved, known_total, _count = _parse(
                        saved_first, mode="team", native=native,
                    )
            for scope, endpoint, params, pid, page in requests:
                if status["attempted"] >= budget:
                    break
                if mode == "team" and page > known_total:
                    break
                if scope in completed:
                    continue
                if mode == "team":
                    old_scope = f"enrich:players:{native}:{season}:p{page}"
                    raw_existing = ProviderRawSnapshot.objects.filter(
                        provider=provider,
                        endpoint="/players",
                        request_key__in=(scope, old_scope),
                        fetched_at__gte=now - timedelta(days=365),
                    ).order_by("-fetched_at", "-pk").values_list(
                        "payload", flat=True,
                    ).first()
                    if isinstance(raw_existing, dict):
                        found, known_total, _n = _parse(
                            raw_existing, mode="team", native=native,
                        )
                        status["players_updated"] += _save_player_codes(
                            team_id, native, found,
                        )
                        completed.add(scope)
                        continue
                with transaction.atomic():
                    if ProviderFetchRun.objects.filter(
                        provider=provider, scope_key=scope,
                        started_at__gte=now - ATTEMPT_COOLDOWN,
                    ).exclude(status="failed", request_count=0).exists():
                        continue
                    run = ProviderFetchRun.objects.create(
                        provider=provider, capability="player_identity",
                        scope_key=scope, scope={"team_id": team_id,
                                                "external_id": native,
                                                "player_id": pid or ""},
                        status="running", request_count=0,
                    )
                before = client.request_count
                payload = None
                paused = False
                err = ""
                try:
                    payload = client.get(endpoint, params, use_cache=False)
                except QuotaPaused:
                    paused = True
                    err = "quota_paused"
                except Exception as exc:
                    err = type(exc).__name__
                requests_used = max(0, client.request_count - before)
                status["http"] += requests_used
                status["attempted"] += 1
                found, total, count = _parse(
                    payload, mode=mode, native=native, requested_player=pid,
                )
                # Match-only players cannot be written to a full roster,
                # but their saved RAW profiles are delivered by Product Sync.
                status["profiles_with_nationality"] += len(found)
                if mode == "team" and isinstance(payload, dict):
                    known_total = total if count else page
                stamp = timezone.now()
                raw = json.dumps(
                    payload if isinstance(payload, dict) else {},
                    ensure_ascii=False, separators=(",", ":"),
                ).encode("utf-8")
                with transaction.atomic():
                    run.finished_at = stamp
                    run.request_count = requests_used
                    run.status = "success" if found else "failed"
                    run.success_count = len(found)
                    run.empty_count = int(bool(payload) and not found)
                    run.error_count = int(bool(err))
                    run.error = err
                    run.save()
                    if isinstance(payload, dict) and requests_used:
                        ProviderRawSnapshot.objects.create(
                            provider=provider, fetch_run=run,
                            capability="player_identity", phase="unknown",
                            endpoint="/" + endpoint, request_key=scope,
                            request_params=params,
                            external_team_id=native,
                            external_player_id=pid or "",
                            fetched_at=stamp, http_status=200,
                            semantic_status="success" if found else "empty",
                            payload=payload, payload_size_bytes=len(raw),
                            content_sha256=hashlib.sha256(raw).hexdigest(),
                            collector_version="player_nationality_v1",
                            schema_version="api_football_v3",
                            metadata={"model_eligible": False,
                                      "identity": "api_football_native_id"},
                        )
                status["players_updated"] += _save_player_codes(team_id, native, found)
                completed.add(scope)
                if paused:
                    return dict(status, status="QUOTA_PAUSED")
    finally:
        client.close()
    return dict(status, status="COMPLETE")


class Command(BaseCommand):
    help = "Fill verified player citizenship with the shared API quota."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--max-requests", type=int, default=8)
        parser.add_argument("--mode", choices=("auto", "team", "profile"), default="auto")
        parser.add_argument("--season", type=int, default=2026)

    def handle(self, *args, **options):
        self.stdout.write(
            "API PLAYER NATIONALITY: " + repr(collect(
                apply=options["apply"], max_requests=options["max_requests"],
                mode=options["mode"], season=options["season"],
            ))
        )
