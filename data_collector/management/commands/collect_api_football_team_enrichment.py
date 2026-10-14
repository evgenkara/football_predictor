"""Quota-safe enrichment: coaches, transfers, season/team stats, injuries.

One API-Football request per hub invocation, max 24 calls/day, sharing the
established match_center API-Football quota ledger. Full native JSON is kept
in ProviderRawSnapshot; no inference of availability or xG from other fields.
Historical match ratings are already archived by GlobalApiFootballCollector
as /fixtures/players and are intentionally NOT double-polled here.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import timedelta
from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from data_collector.api_football.client import ApiFootballClient
from data_collector.api_football.quota import QuotaPaused
from data_collector.management.commands.collect_api_football_team_squads import configure_quota
from football.models import ExternalTournamentId, ExternalTeamId, Match, Team
from provider_data.models import (
    Provider, ProviderFetchRun, ProviderRawSnapshot, ProviderSnapshotCapability,
)

DAILY_CAP = 24
KINDS = (
    ("coachs", "coachs", "team_identity", 30),
    ("transfers", "transfers", "player_identity", 7),
    ("teams/statistics", "teams/statistics", "prematch_context", 7),
    ("players", "players", "historical_player_stats", 14),
    ("injuries", "injuries", "injuries", 1),
)


def _league_and_season(team_id, now):
    qs = Match.objects.filter(
        start_timestamp__gte=now-timedelta(days=21),
        start_timestamp__lte=now+timedelta(days=21),
    ).filter(Q(home_team_id=team_id) | Q(away_team_id=team_id)).select_related("season").order_by("-start_timestamp")[:25]
    for match in qs:
        ext = ExternalTournamentId.objects.filter(
            tournament_id=match.tournament_id, provider="api_football"
        ).values_list("external_id",flat=True).first()
        if not ext or not str(ext).isdigit():
            continue
        season = str(match.season.name if match.season else "")
        match_year = re.search(r"(20\d{2})",season)
        if not match_year:
            continue
        year = int(match_year.group(1))
        if 2000 <= year <= now.year+1:
            return str(ext),year
    return None


def _due(p, scope, now, days):
    return not ProviderFetchRun.objects.filter(
        provider=p, scope_key=scope,
        started_at__gte=now-timedelta(days=days),
    ).exists()


def _active_team_keys(now):
    """Include existing registered squads; roster freshness is unrelated to
    whether their coaches, injuries or season statistics need refreshing."""
    fixture_teams=Match.objects.filter(
        start_timestamp__gte=now-timedelta(days=14),
        start_timestamp__lte=now+timedelta(days=21),
    ).order_by("start_timestamp").values_list(
        "home_team_id","away_team_id"
    )[:900]
    ids=set()
    for home,away in fixture_teams:
        ids.add(home)
        ids.add(away)
    result=[]
    for team_id,ext in ExternalTeamId.objects.filter(
        team_id__in=ids,provider="api_football",
    ).order_by("team_id").values_list(
        "team_id", "external_id"
    ).iterator(chunk_size=200):
        if str(ext).isdigit() and int(ext)>0:
            result.append((team_id,int(ext)))
    return result


def _player_page(provider, external_team_id, season):
    base=f"enrich:players:{external_team_id}:{season}"
    last=ProviderRawSnapshot.objects.filter(
        provider=provider,endpoint="/players",
        request_key__startswith=base+":p",
        semantic_status__in=("success","empty"),
    ).order_by("-fetched_at","-pk").values(
        "payload","request_params"
    ).first()
    if last is None:
        return 1
    paging=(last.get("payload") or {}).get("paging") or {}
    current=(last.get("request_params") or {}).get("page") or 1
    if (type(current) is int and type(paging.get("total")) is int
            and 1<=current<paging["total"]<=100):
        return current+1
    return 1


def select_work(now=None):
    now = now or timezone.now()
    provider = Provider.objects.filter(slug="api_football",is_enabled=True).first()
    if provider is None:
        return ("PROVIDER_UNAVAILABLE", None)
    if ProviderFetchRun.objects.filter(
        provider=provider,scope_key__startswith="enrich:",
        started_at__gte=now-timedelta(hours=24),
    ).count() >= DAILY_CAP:
        return ("DAILY_CAP",None)
    teams = _active_team_keys(now)
    if not teams:
        return ("NO_TEAMS",None)
    # Previous [:16] selected the same lowest canonical IDs on EVERY run,
    # excluding almost all clubs from /players season profiles indefinitely.
    # Rotate a stable 16-club window HOURLY; no permanently excluded IDs.
    # A whole-day rotation would starve leagues when there are many clubs.
    window = 16
    batches = (len(teams) + window - 1) // window
    offset = ((now.date().toordinal() * 24 + now.hour) % batches) * window
    teams = teams[offset:offset + window]
    # Within the selected cohort, preserve established capability fairness.
    candidates=[]
    for tid,ext in teams:
        season = _league_and_season(tid,now)
        for name,endpoint,cap,age in KINDS:
            if name in ("teams/statistics","players") and not season:
                continue
            params={"team":ext}
            if name == "teams/statistics":
                params.update({"league":int(season[0]),"season":season[1]})
            elif name == "players":
                params.update({"season":season[1],
                               "page":_player_page(provider,ext,season[1])})
            scope=("enrich:"+name+":"+str(ext)+
                   (":"+str(season[1]) if name in ("teams/statistics","players") else "")+
                   (":p"+str(params["page"]) if name=="players" else ""))
            if not _due(provider,scope,now,age):
                continue
            prev = ProviderFetchRun.objects.filter(
                provider=provider,scope_key__startswith="enrich:"+name+":"
            ).order_by("-started_at").values_list("started_at",flat=True).first()
            candidates.append((prev or now-timedelta(days=10000),
                               tid,ext,name,endpoint,cap,params,scope))
    if not candidates:
        return ("NO_DUE_CAPABILITIES",None)
    row = min(candidates,key=lambda x:(x[0],x[1],x[3]))
    return ("DUE",{
        "team_id":row[1],"external_team_id":row[2],
        "kind":row[3],"endpoint":row[4],"capability":row[5],
        "params":row[6],"scope":row[7],
    })


def collect_once(apply=False):
    gate = configure_quota()
    if gate != "READY":
        return {"status":gate,"http":0}
    state,work=select_work()
    if state != "DUE" or not apply:
        return {"status":state,"http":0,
                "kind":work["kind"] if work else None}
    provider=Provider.objects.get(slug="api_football")
    now=timezone.now()
    with transaction.atomic():
        p=Provider.objects.select_for_update().get(pk=provider.pk)
        if not _due(p,work["scope"],now,1):
            return {"status":"ALREADY_RUNNING","http":0}
        if ProviderFetchRun.objects.filter(
            provider=p,scope_key__startswith="enrich:",
            started_at__gte=now-timedelta(hours=24),
        ).count() >= DAILY_CAP:
            return {"status":"DAILY_CAP","http":0}
        run=ProviderFetchRun.objects.create(
            provider=p,capability=work["capability"],
            scope_key=work["scope"],scope={
                "endpoint":work["endpoint"],
                "params":work["params"],
                "canonical_team_id":work["team_id"],
            },status="running",started_at=now,
        )
    client=None
    response=None
    http=0
    error=""
    try:
        client=ApiFootballClient(max_retries=0)
        if client.quota is None or client.quota.consumer != "match_center":
            raise RuntimeError("Refusing API-Football without shared match_center quota")
        response=client.get(work["endpoint"],work["params"],use_cache=False)
    except QuotaPaused:
        error="quota_paused"
    except Exception as exc:
        error=type(exc).__name__
    finally:
        if client:
            http=client.request_count
            client.close()
    now=timezone.now()
    rows=response.get("response") if isinstance(response,dict) else None
    valid=(isinstance(response,dict) and not response.get("errors")
           and isinstance(rows,(dict,list)))
    count = (len(rows) if isinstance(rows,list) else int(bool(rows))) if valid else 0
    packed=(json.dumps(response,ensure_ascii=False,separators=(",",":")).encode()
            if isinstance(response,dict) else b"")
    with transaction.atomic():
        run.finished_at=now
        run.request_count=http
        run.status="success" if valid else "failed"
        run.success_count=int(valid)
        run.empty_count=int(valid and count==0)
        run.error_count=int(not valid)
        run.error=error
        run.save()
        if isinstance(response,dict) and http:
            snap=ProviderRawSnapshot.objects.create(
                provider=provider,fetch_run=run,
                capability=work["capability"],phase="unknown",
                endpoint="/"+work["endpoint"],
                request_key=work["scope"],request_params=work["params"],
                external_team_id=str(work["external_team_id"]),
                fetched_at=now,http_status=200,
                semantic_status=("success" if count else "empty") if valid else "error",
                payload=response,payload_size_bytes=len(packed),
                content_sha256=hashlib.sha256(packed).hexdigest(),
                collector_version="api_football_team_enrichment_v1",
                metadata={"kind":work["kind"],"model_eligible":False,
                          "fetched_at":now.isoformat(),
                          "feature_availability":"point_in_time_only",
                          "xg_observed":False},
            )
            ProviderSnapshotCapability.objects.create(
                snapshot=snap,capability=work["capability"],
                semantic_status=("success" if count else "empty") if valid else "error",
                item_count=count,metadata={"team_id":work["team_id"],
                                            "endpoint":work["endpoint"]},
            )
    return {"status":"SAVED" if valid else "FAILED",
            "kind":work["kind"],"rows":count,"http":http,
            "team_id":work["team_id"]}


class Command(BaseCommand):
    help="Fill team transfers, injuries/suspensions, coaches and statistics RAW"

    def add_arguments(self,parser):
        parser.add_argument("--apply",action="store_true")

    def handle(self,*args,**options):
        self.stdout.write("TEAM ENRICH RAW: "+
                          repr(collect_once(apply=bool(options["apply"]))))
