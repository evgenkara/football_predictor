"""Resolve missing BSD club identities by reciprocal elimination IN SAME SEASON.

Only fixture participants in the same known canonical Season are compared.
A lone unmatched BSD club and lone unmatched API club provide a candidate;
require independent season confirmation across two seasons OR a native
name-equivalence proof. Never use absence alone as verified cross-provider ID.
"""
from collections import defaultdict, Counter
from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from football.models import Team, Tournament, Match, Season, ExternalTeamId
from provider_data.models import Provider, ProviderEntityLink
from provider_data.management.commands.resolve_bsd_global_identity import parse_dt
from provider_data.services.bsd_team_first_identity import exact_name,category_conflict
from provider_data.management.commands.link_bsd_clubs_all_seasons import alias_key

def resolve_elimination(bsd_seasons, api_seasons, fixed, eligible):
    evidence=defaultdict(set)
    for key,bteams in bsd_seasons.items():
        ateams=api_seasons.get(key,set())
        if not ateams:continue
        known_b={b for b in bteams if b in fixed}
        # Any mapped team absent on the counterpart disqualifies this season;
        # incomplete fixture archives must not masquerade as full rosters.
        if any(fixed[b] not in ateams for b in known_b):continue
        known_a={fixed[b] for b in known_b}
        ub=bteams-set(fixed)
        ua=ateams-known_a
        if len(ub)==len(ua)==1:
            sid=next(iter(ub));cid=next(iter(ua))
            if cid in eligible:
                evidence[sid].add((key,cid))
    candidates={}
    for sid,proofs in evidence.items():
        targets={c for _,c in proofs}
        if len(targets)==1 and len({k for k,_ in proofs})>=2:
            candidates[sid]=next(iter(targets))
    reverse=Counter(candidates.values())
    return {s:t for s,t in candidates.items() if reverse[t]==1}

def plan():
    bsd=Provider.objects.get(slug="bsd_football")
    tct=ContentType.objects.get_for_model(Tournament)
    teamct=ContentType.objects.get_for_model(Team)
    seasonct=ContentType.objects.get_for_model(Season)
    league_map=dict(ProviderEntityLink.objects.filter(
        provider=bsd,entity_type="tournament",is_verified=True,decision="accepted",
        canonical_content_type=tct).values_list("external_id","canonical_object_id"))
    season_map=dict(ProviderEntityLink.objects.filter(
        provider=bsd,entity_type="season",is_verified=True,decision="accepted",
        canonical_content_type=seasonct).values_list("external_id","canonical_object_id"))
    team_rows={r.external_id:r for r in ProviderEntityLink.objects.filter(
        provider=bsd,entity_type="team").iterator(chunk_size=2000)}
    fixed={sid:r.canonical_object_id for sid,r in team_rows.items()
           if r.is_verified and r.decision=="accepted" and
           r.canonical_content_type_id==teamct.pk}
    bsd_seasons=defaultdict(set)
    evs=ProviderEntityLink.objects.filter(
        provider=bsd,entity_type="match").values_list("evidence",flat=True)
    for ev in evs.iterator(chunk_size=4000):
        if not isinstance(ev,dict):continue
        league=league_map.get(str(ev.get("league_id") or ""))
        s=season_map.get(str(ev.get("season_id") or ""))
        if not league or not s:continue
        key=(league,s)
        for col in ("home_team_id","away_team_id"):
            val=ev.get(col)
            if val is not None and str(val) in team_rows:
                bsd_seasons[key].add(str(val))
    api_seasons=defaultdict(set)
    matches=Match.objects.filter(tournament_id__in=set(league_map.values())
        ).values_list("tournament_id","season_id","home_team_id","away_team_id")
    for tid,s,h,a in matches.iterator(chunk_size=5000):
        api_seasons[(tid,s)].update((h,a))
    targets={row.team_id:row.team for row in ExternalTeamId.objects.filter(
        provider="api_football").select_related("team").iterator(chunk_size=2000)}
    proposed=resolve_elimination(bsd_seasons,api_seasons,fixed,set(targets))
    ready=[]
    stats=Counter()
    for sid,cid in proposed.items():
        row=team_rows[sid]
        if row.is_verified or row.decision in ("ambiguous","rejected"):continue
        if row.canonical_object_id is not None and (
            row.canonical_content_type_id!=teamct.pk or row.canonical_object_id!=cid):
            continue
        team=targets[cid]
        if category_conflict(row.external_name,"",team):continue
        if not (exact_name(row.external_name)==exact_name(team.name) or
                alias_key(row.external_name)==alias_key(team.name)):
            # Elimination across two seasons supports discovery, not verification,
            # unless existing independent team-name identity is also confirmed.
            stats["not_independently_named"]+=1
            continue
        if cid in fixed.values():continue
        ready.append((row.pk,sid,cid))
    ready.sort()
    stats["ready"]=len(ready)
    stats["candidate_eliminations"]=len(proposed)
    stats["bsd_season_groups"]=len(bsd_seasons)
    return ready,dict(stats)

class Command(BaseCommand):
    help="Reciprocal club elimination in matched competition+season"
    def add_arguments(self,p):
        p.add_argument("--apply",action="store_true")
        p.add_argument("--expected-count",type=int)
    def handle(self,*args,**o):
        rows,stats=plan()
        self.stdout.write("SEASON_ELIMINATION "+repr(stats))
        self.stdout.write("READY_COUNT="+str(len(rows)))
        if not o["apply"]:
            self.stdout.write("MODE=PREVIEW HTTP=0 DB_WRITES=0 VPS=UNTOUCHED")
            return
        if not rows or o["expected_count"]!=len(rows):
            raise CommandError("Exact preview count required")
        bsd=Provider.objects.get(slug="bsd_football")
        ct=ContentType.objects.get_for_model(Team)
        with transaction.atomic():
            Provider.objects.select_for_update().get(pk=bsd.pk)
            if plan()[0]!=rows:raise CommandError("Stale plan")
            for pk,sid,cid in rows:
                row=ProviderEntityLink.objects.select_for_update().get(pk=pk)
                if row.is_verified or row.decision in ("ambiguous","rejected"):
                    raise CommandError("Concurrent conflicting link")
                if ProviderEntityLink.objects.filter(
                    provider=bsd,entity_type="team",is_verified=True,decision="accepted",
                    canonical_content_type=ct,canonical_object_id=cid
                ).exclude(pk=pk).exists():
                    raise CommandError("Reverse collision")
                row.canonical_content_type=ct
                row.canonical_object_id=cid
                row.decision="accepted"
                row.is_verified=True
                row.resolution_method="provider_id"
                row.confidence=1.0
                row.evidence={**(row.evidence or {}),
                    "verified_rule":"two_seasons_reciprocal_elimination_and_native_name_v1"}
                row.save()
        self.stdout.write("NEW_CLUBS="+str(len(rows))+" HTTP=0 VPS=UNTOUCHED")
