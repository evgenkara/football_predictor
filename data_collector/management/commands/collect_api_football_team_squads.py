"""Collect official current club rosters with protected API-Football quota.

No migration: native JSON remains append-only in ProviderRawSnapshot; compact
validated list is projected into Team.raw_data so existing Product Sync exports
it. Max 20 requests/day; 1 per hub cycle; 21-day freshness. Never consumes
outside the existing shared match_center quota ledger.
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from football.models import ExternalTeamId, Match, Team
from provider_data.models import Provider, ProviderFetchRun, ProviderRawSnapshot
from data_collector.api_football.client import ApiFootballClient
from data_collector.api_football.quota import QuotaPaused, DailyQuota

DAILY_CAP = 20  # shared 650/day match_center pool still enforces hard quota
FRESH_DAYS = 21  # preserve scarce requests for new clubs; product accepts <=30d


def configure_quota():
    env = os.environ
    if not env.get("API_FOOTBALL_API_KEY"):
        return "KEY_MISSING"
    from data_collector.api_football.archive_policy import BUDGETS
    expected = dict(BUDGETS, match_center=650)
    if env.get("API_FOOTBALL_QUOTA_CONSUMER", "match_center") != "match_center":
        return "QUOTA_CONSUMER_CONFLICT"
    if env.get("API_FOOTBALL_QUOTA_BUDGETS"):
        try:
            if json.loads(env["API_FOOTBALL_QUOTA_BUDGETS"]) != expected:
                return "QUOTA_POLICY_MISMATCH"
        except (ValueError, TypeError):
            return "QUOTA_POLICY_INVALID"
    env.setdefault("API_FOOTBALL_QUOTA_LEDGER",
                   str(Path(settings.BASE_DIR) / "logs/api_football_quota.json"))
    env.setdefault("API_FOOTBALL_QUOTA_CONSUMER","match_center")
    env.setdefault("API_FOOTBALL_QUOTA_BUDGETS",
                   json.dumps(expected, separators=(",",":")))
    return "READY"


def team_candidates(now):
    """Prefer upcoming teams; never repeatedly select a failed 24h attempt.

    Use the same active-club horizon as the website inventory. No provider
    HTTP, no extra quota: one match scan and the existing shared ledger.
    """
    fixtures = Match.objects.filter(
        start_timestamp__gte=now - timedelta(days=90),
        start_timestamp__lte=now + timedelta(days=45),
    ).values_list("home_team_id", "away_team_id", "start_timestamp")
    ids = set()
    next_kickoff = {}
    for home, away, kickoff in fixtures.iterator(chunk_size=1000):
        for team_id in (home, away):
            ids.add(team_id)
            if kickoff >= now and (
                team_id not in next_kickoff or kickoff < next_kickoff[team_id]
            ):
                next_kickoff[team_id] = kickoff
    if not ids:
        return []
    # A failed/empty HTTP response does not update the team's squad timestamp.
    # Exclude its scope here, or the same oldest candidate blocks every tick.
    attempted = set(ProviderFetchRun.objects.filter(
        provider__slug="api_football",
        scope_key__startswith="team_squad:",
        started_at__gte=now - timedelta(hours=24),
    ).values_list("scope_key", flat=True))
    links = ExternalTeamId.objects.filter(
        team_id__in=ids, provider="api_football",
    ).select_related("team")
    ranked = []
    for link in links.iterator(chunk_size=250):
        try:
            ext = int(link.external_id)
            if ext <= 0:
                continue
        except (TypeError, ValueError):
            continue
        if f"team_squad:{ext}" in attempted:
            continue
        native = (link.team.raw_data or {}).get("api_football_current_squad") or {}
        try:
            fetched = timezone.datetime.fromisoformat(native["captured_at"])
            if fetched.tzinfo is None:
                fetched = None
        except (KeyError, TypeError, ValueError):
            fetched = None
        if fetched and fetched >= now - timedelta(days=FRESH_DAYS):
            continue
        # Future fixture is more valuable to visitors; oldest missing/stale
        # squads go first within that tier. Sorting is stable by team ID.
        priority = (
            0 if link.team_id in next_kickoff else 1,
            fetched or now - timedelta(days=36500),
            next_kickoff.get(link.team_id, now + timedelta(days=365)),
        )
        ranked.append((priority, link.team_id, ext))
    return sorted(ranked, key=lambda row: (row[0], row[1]))


def _project(team,ext,response,now):
    if not isinstance(response,dict) or response.get("errors"):
        return None
    rows=response.get("response")
    if not isinstance(rows,list):
        return None
    found=[row for row in rows if isinstance(row,dict)
           and isinstance(row.get("team"),dict)
           and str(row["team"].get("id"))==str(ext)]
    if len(found)!=1 or not isinstance(found[0].get("players"),list):
        return None
    seen=set()
    players=[]
    for row in found[0]["players"]:
        if not isinstance(row,dict):
            continue
        rid=row.get("id")
        name=str(row.get("name") or "").strip()
        if not name or not str(rid or "").isdigit():
            continue
        if str(rid) in seen:
            continue
        seen.add(str(rid))
        number=row.get("number")
        from web.services.player_nationality import country_code
        players.append({
            "id":rid, "name":name,
            "number":number if isinstance(number,int) and not isinstance(number,bool) else None,
            "position":str(row.get("position") or "")[:48],
            "age":row.get("age") if isinstance(row.get("age"),int) else None,
            "photo":str(row.get("photo") or "")[:500],
            "nationality":country_code(row.get("nationality")) or "",
        })
    # Reject non-roster responses; genuine squads normally contain >11 players.
    if len(players)<11 or len(players)>120:
        return None
    return {"team_api_id":ext,"captured_at":now.isoformat(),
            "source":"api_football/players/squads",
            "players":players, "count":len(players)}


def collect_once(*,apply=False):
    gate=configure_quota()
    if gate!="READY":
        return {"status":gate,"http":0}
    provider=Provider.objects.filter(slug="api_football").first()
    if provider is None or not provider.is_enabled:
        return {"status":"PROVIDER_UNAVAILABLE","http":0}
    now=timezone.now()
    daily=ProviderFetchRun.objects.filter(
        provider=provider, scope_key__startswith="team_squad:",
        started_at__gte=now-timedelta(hours=24),
    ).count()
    if daily>=DAILY_CAP:
        return {"status":"SQUAD_DAILY_CAP","http":0}
    candidates=team_candidates(now)
    if not candidates:
        return {"status":"NO_STALE_UPCOMING_TEAMS","http":0}
    _,team_id,ext=candidates[0]
    scope=f"team_squad:{ext}"
    if ProviderFetchRun.objects.filter(
        provider=provider,scope_key=scope,
        started_at__gte=now-timedelta(hours=24),
    ).exists():
        return {"status":"TEAM_RECENT_ATTEMPT","http":0}
    if not apply:
        return {"status":"DUE","team_id":team_id,"http":0}
    # Pre-debit logical run. Actual HTTP debit is handled by DailyQuota. This
    # ensures even an empty/error response is not immediately hammered.
    with transaction.atomic():
        provider=Provider.objects.select_for_update().get(pk=provider.pk)
        if ProviderFetchRun.objects.filter(
            provider=provider,scope_key=scope,
            started_at__gte=now-timedelta(hours=24),
        ).exists():
            return {"status":"TEAM_RECENT_ATTEMPT","http":0}
        run=ProviderFetchRun.objects.create(
            provider=provider,capability="player_identity",
            scope_key=scope,scope={"team_id":team_id,"external_id":ext},
            status="running",request_count=0,started_at=now,
        )
    client=None
    try:
        client=ApiFootballClient(max_retries=0)
        if client.quota is None or client.quota.consumer!="match_center":
            raise RuntimeError("unmetered API Football connection refused")
        response=client.get("players/squads", {"team":ext},use_cache=False)
        attempted=client.request_count
    except QuotaPaused:
        attempted=client.request_count if client else 0
        run.status="failed"
        run.error="quota_paused"
        response=None
    except Exception as exc:
        attempted=client.request_count if client else 0
        run.status="failed"
        run.error=type(exc).__name__
        response=None
    finally:
        if client:
            client.close()
    now=timezone.now()
    squad=_project(Team.objects.get(pk=team_id),ext,response,now)
    if isinstance(response,dict):
        safe_raw=json.dumps(response,ensure_ascii=False,separators=(",",":")).encode()
    else:
        safe_raw=b"{}"
    with transaction.atomic():
        run.finished_at=now
        run.request_count=attempted
        run.status="success" if squad else "failed"
        run.success_count=int(bool(squad))
        run.empty_count=int(attempted>0 and not squad)
        run.error_count=int(not squad)
        run.save()
        if isinstance(response,dict) and attempted:
            ProviderRawSnapshot.objects.create(
                provider=provider,fetch_run=run,
                capability="player_identity",phase="unknown",
                endpoint="/players/squads",request_key=scope,
                request_params={"team":ext},
                external_team_id=str(ext),fetched_at=now,
                semantic_status="success" if squad else "empty",
                http_status=200,payload=response,
                payload_size_bytes=len(safe_raw),
                content_sha256=hashlib.sha256(safe_raw).hexdigest(),
                collector_version="api_football_team_squads_v1",
                schema_version="api_football_v3",
                metadata={"source":"api_football","model_eligible":False,
                          "current_team_roster":bool(squad)},
            )
        if squad:
            team=Team.objects.select_for_update().get(pk=team_id)
            raw=dict(team.raw_data or {})
            raw["api_football_current_squad"]=squad
            team.raw_data=raw
            team.save(update_fields=["raw_data"])
    return {"status":"SAVED" if squad else "NO_USABLE_SQUAD",
            "http":attempted,"team_id":team_id,
            "players":len(squad["players"]) if squad else 0}


def replay_saved_squads(*, days=30):
    """Project already downloaded API-Football /players/squads, HTTP=0.

    Raw snapshot identity and semantic success are required; never overwrite
    a more recent team observation or transport other provider player IDs.
    """
    now = timezone.now()
    snapshots = ProviderRawSnapshot.objects.filter(
        provider__slug="api_football",
        endpoint="/players/squads",
        semantic_status="success",
        fetched_at__gte=now-timedelta(days=days),
        fetched_at__lte=now,
    ).order_by("-fetched_at", "-pk").values_list(
        "external_team_id", "fetched_at", "payload",
    )[:5000]
    native_to_id = {}
    for pk, external in ExternalTeamId.objects.filter(
        provider="api_football",
    ).values_list("team_id", "external_id"):
        native = str(external)
        if native in native_to_id:
            # Never guess which canonical club owns a duplicated native ID.
            native_to_id[native] = None
        else:
            native_to_id[native] = pk
    done = set()
    saved = 0
    player_count = 0
    for native, stamp, payload in snapshots.iterator(chunk_size=25):
        native = str(native)
        if native in done:
            continue
        done.add(native)
        team_id = native_to_id.get(native)
        if not team_id:
            continue
        with transaction.atomic():
            team = Team.objects.select_for_update().get(pk=team_id)
            existing = (team.raw_data or {}).get("api_football_current_squad") or {}
            try:
                previous = timezone.datetime.fromisoformat(
                    str(existing.get("captured_at") or "")
                )
            except (ValueError, TypeError):
                previous = None
            if previous is not None and timezone.is_aware(previous) and previous >= stamp:
                continue
            projected = _project(team, native, payload, stamp)
            if not projected:
                continue
            raw = dict(team.raw_data or {})
            raw["api_football_current_squad"] = projected
            team.raw_data = raw
            team.save(update_fields=["raw_data"])
            saved += 1
            player_count += len(projected["players"])
    return {"teams_recovered": saved, "players_recovered": player_count,
            "http": 0}


def collect_many(*, apply=False, max_requests=1):
    """Fill more clubs per run without creating any new quota path.

    Each collect_once invocation holds its own shared match_center quota
    check, daily subcap and team-level request cooldown.
    """
    if not 1 <= max_requests <= DAILY_CAP:
        raise ValueError("max_requests must be 1..20")
    if not apply:
        return collect_once(apply=False)
    repaired = replay_saved_squads()
    outcomes = []
    http = 0
    saved = 0
    players = 0
    stop = None
    for _ in range(max_requests):
        result = collect_once(apply=True)
        outcomes.append(result)
        used = int(result.get("http") or 0)
        http += used
        if result.get("status") == "SAVED":
            saved += 1
            players += int(result.get("players") or 0)
        # No HTTP means the provider/quota/collection gate blocked progress.
        # Never loop on an unchanged candidate or a disabled API.
        if used <= 0:
            stop = result.get("status")
            break
    return {
        "status": "COMPLETE" if stop is None else stop,
        "requests": http,
        "teams_saved": saved,
        "players_saved": players,
        "offline_recovery": repaired,
        "attempts": len(outcomes),
    }


class Command(BaseCommand):
    help="Collect API-Football registered rosters using the shared quota."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument(
            "--max-requests", type=int, default=1,
            help="Hard cap 1..20 for this invocation; default remains 1.",
        )

    def handle(self, *args, **opts):
        result = collect_many(
            apply=bool(opts["apply"]), max_requests=opts["max_requests"],
        )
        self.stdout.write("TEAM SQUAD RAW: " + repr(result))
