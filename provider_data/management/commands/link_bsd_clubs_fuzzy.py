"""Offline fuzzy BSD to API club identity: tournament constrained and reciprocal.

Name similarity discovers candidates; independent same-league participation,
team category, reciprocal margin and verified opponent match evidence constrain.
Avoid exact-name and fixture-only rigidity. Never manufacture native IDs.
"""
from collections import defaultdict, Counter
from difflib import SequenceMatcher
from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from football.models import Match, Team, Tournament, ExternalTeamId
from provider_data.models import Provider, ProviderEntityLink
from provider_data.management.commands.link_bsd_clubs_all_seasons import (
    alias_key, extended_alias_key, memberships,
)
from provider_data.services.bsd_team_first_identity import category_conflict

def similarity(a,b):
    a=extended_alias_key(a) or alias_key(a)
    b=extended_alias_key(b) or alias_key(b)
    if not a or not b:return 0.0
    return SequenceMatcher(None,a,b).ratio()

def rank_unique(items,minimum=.88,margin=.08):
    """Require a uniquely strong contender, not the strongest weak guess."""
    if not items:return None
    ordered=sorted(items,key=lambda p:(-p[1],p[0]))
    best=ordered[0]
    if best[1]<minimum:return None
    if len(ordered)>1 and best[1]-ordered[1][1]<margin:return None
    return best[0]

def plan(show_below=False, floor=0.55):
    bsd=Provider.objects.get(slug="bsd_football")
    tct=ContentType.objects.get_for_model(Tournament)
    ct=ContentType.objects.get_for_model(Team)
    leagues=dict(ProviderEntityLink.objects.filter(provider=bsd,
        entity_type="tournament",is_verified=True,decision="accepted",
        canonical_content_type=tct).values_list("external_id","canonical_object_id"))
    rows={r.external_id:r for r in ProviderEntityLink.objects.filter(
        provider=bsd,entity_type="team").iterator(chunk_size=3000)}
    fixed={sid:r.canonical_object_id for sid,r in rows.items()
        if r.is_verified and r.decision=="accepted" and r.canonical_content_type_id==ct.pk}
    owned=set(fixed.values())
    eligible={x.team_id:x.team for x in ExternalTeamId.objects.filter(
        provider="api_football").select_related("team").iterator(chunk_size=3000)}
    # Entire saved BSD match archive, including unlinked season IDs.
    evidence=ProviderEntityLink.objects.filter(provider=bsd,entity_type="match"
        ).values_list("evidence",flat=True)
    source=memberships(evidence.iterator(chunk_size=5000),leagues)
    api_members=defaultdict(set)
    for tid,h,a in Match.objects.filter(tournament_id__in=set(leagues.values())
        ).values_list("tournament_id","home_team_id","away_team_id"
        ).iterator(chunk_size=5000):
        api_members[tid].update((h,a))
    by_league=defaultdict(set)
    for tid,team_ids in api_members.items():
        for cid in team_ids:
            if cid in eligible and cid not in owned:
                by_league[tid].add(cid)
    claims={}
    stats=Counter()
    below=[]
    league_names=dict(Tournament.objects.filter(pk__in=set(leagues.values())).values_list('pk','name'))
    for sid,row in rows.items():
        if sid in fixed or row.is_verified or row.decision in ("rejected","ambiguous"):
            continue
        leagues_for_team=source.get(sid,set())
        if not leagues_for_team:
            stats["without_competition"]+=1
            continue
        candidates=set().union(*(by_league.get(tid,set()) for tid in leagues_for_team))
        if not candidates:
            stats["no_unclaimed_api_participants"]+=1
            continue
        scored=[]
        for cid in candidates:
            team=eligible[cid]
            if category_conflict(row.external_name,"",team):continue
            score=max(similarity(row.external_name,n) for n in
                (team.name,team.short_name) if n)
            if score >= (floor if show_below else .78):
                scored.append((cid,score))
        if show_below:
            ranked=sorted(scored,key=lambda x:(-x[1],x[0]))
            if ranked and floor<=ranked[0][1]<.88:
                top=ranked[:3]
                below.append({
                    "bsd_id":sid,
                    "bsd_name":row.external_name,
                    "leagues":", ".join(sorted(league_names.get(t,str(t)) for t in leagues_for_team)),
                    "candidates":[(cid,eligible[cid].name,round(score,4)) for cid,score in top],
                    "gap":round(top[0][1]-top[1][1],4) if len(top)>1 else None,
                    "preclaim":row.canonical_object_id,
                })
            scored=[(cid,score) for cid,score in scored if score>=.78]
        chosen=rank_unique(scored)
        if chosen is None:
            stats["ambiguous_or_weak"]+=1
            continue
        if row.canonical_object_id is not None and (
            row.canonical_content_type_id!=ct.pk or row.canonical_object_id!=chosen):
            stats["preclaim_conflict"]+=1
            continue
        claims[sid]=(chosen,next(score for cid,score in scored if cid==chosen))
    reverse=Counter(cid for cid,_ in claims.values())
    ready=sorted((rows[sid].pk,sid,cid,round(score,5))
        for sid,(cid,score) in claims.items() if reverse[cid]==1)
    stats["ready"]=len(ready)
    stats["scored_unique"]=len(claims)
    stats["total_unresolved"]=len(rows)-len(fixed)
    if show_below:
        below.sort(key=lambda x:(-x["candidates"][0][2],x["bsd_name"],x["bsd_id"]))
        return ready,dict(stats),below
    return ready,dict(stats)

class Command(BaseCommand):
    help="Offline reciprocal fuzzy club mapping within verified tournaments"
    def add_arguments(self,p):
        p.add_argument("--apply",action="store_true")
        p.add_argument("--expected-count",type=int)
        p.add_argument("--show-below",action="store_true")
        p.add_argument("--floor",type=float,default=0.55)
    def handle(self,*args,**o):
        if o["show_below"]:
            if o["apply"] or not 0 <= o["floor"] < .88:
                raise CommandError("Use --show-below without --apply; --floor in [0,0.88)")
            _,stats,below=plan(show_below=True,floor=o["floor"])
            self.stdout.write("LOW_FUZZY_COUNT="+str(len(below)))
            for x in below:
                self.stdout.write("BSD="+str(x["bsd_id"])+
                    " | "+x["bsd_name"]+
                    " | TOURNAMENTS="+x["leagues"]+
                    " | OPTIONS="+repr(x["candidates"])+
                    " | GAP="+str(x["gap"])+
                    " | PRECLAIM="+str(x["preclaim"]))
            self.stdout.write("HTTP=0 DB_WRITES=0 VPS=UNTOUCHED")
            return
        ready,stats=plan()
        self.stdout.write("BSD_FUZZY_CLUBS "+repr(stats))
        self.stdout.write("READY_COUNT="+str(len(ready)))
        for pk,sid,cid,score in ready[:25]:
            self.stdout.write("CANDIDATE BSD="+sid+" CANONICAL="+str(cid)+
                              " SIMILARITY="+str(score))
        if not o["apply"]:
            self.stdout.write("MODE=PREVIEW HTTP=0 DB_WRITES=0 VPS=UNTOUCHED")
            return
        if o["expected_count"]!=len(ready) or not ready:
            raise CommandError("Exact nonempty preview count required")
        bsd=Provider.objects.get(slug="bsd_football")
        ct=ContentType.objects.get_for_model(Team)
        with transaction.atomic():
            Provider.objects.select_for_update().get(pk=bsd.pk)
            if plan()[0]!=ready:raise CommandError("Candidate set changed")
            for pk,sid,cid,score in ready:
                row=ProviderEntityLink.objects.select_for_update().get(pk=pk)
                if row.is_verified or row.decision in ("rejected","ambiguous"):
                    raise CommandError("Concurrent claim")
                if row.canonical_object_id is not None and (
                    row.canonical_content_type_id!=ct.pk or row.canonical_object_id!=cid):
                    raise CommandError("Existing claim conflict")
                if ProviderEntityLink.objects.filter(
                    provider=bsd,entity_type="team",is_verified=True,
                    decision="accepted",canonical_content_type=ct,
                    canonical_object_id=cid).exclude(pk=pk).exists():
                    raise CommandError("Reverse ownership collision")
                row.canonical_content_type=ct;row.canonical_object_id=cid
                row.decision="accepted";row.is_verified=True
                row.resolution_method="fuzzy";row.confidence=score
                row.evidence={**(row.evidence or {}),
                    "verified_rule":"reciprocal_fuzzy_name_and_verified_tournament_v1",
                    "name_similarity":score}
                row.save()
        self.stdout.write("NEW_CLUBS="+str(len(ready))+" HTTP=0 VPS=UNTOUCHED")
