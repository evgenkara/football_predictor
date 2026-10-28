"""Recover last missing clubs from a single very strong independent fixture.

Same VERIFIED tournament, verified opponent on correct side, kickoff <= 2min,
same final score, only one canonical fixture, reciprocal global uniqueness.
Pre-existing matches and contradictory other observations veto; missing
API team ID vetoes. No name guesses or fake source IDs.
"""
from collections import defaultdict, Counter
from datetime import timedelta
from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from football.models import Team, Tournament, Match, ExternalTeamId
from provider_data.models import Provider, ProviderEntityLink
from provider_data.management.commands.resolve_bsd_global_identity import parse_dt
from provider_data.services.bsd_team_first_identity import category_conflict

def unique_candidate(source, matches):
    found=[]
    for mid,when,hs,aws,other in matches:
        if when is None or abs((source["when"]-when).total_seconds()) > 120:
            continue
        if (hs,aws)!=source["score"]:
            continue
        found.append((mid,other))
    return found[0] if len(found)==1 else None

def strong_links(proofs, owned, valid):
    result={}
    for sid, claims in proofs.items():
        # A single contradictory independent fixture rejects the ID.
        if len(claims)!=1:continue
        cid, fixtures=next(iter(claims.items()))
        if cid in owned or cid not in valid or not fixtures:continue
        result[sid]=cid
    reverse=Counter(result.values())
    return {sid:cid for sid,cid in result.items() if reverse[cid]==1}

def plan():
    bsd=Provider.objects.get(slug="bsd_football")
    ct=ContentType.objects.get_for_model(Team)
    tct=ContentType.objects.get_for_model(Tournament)
    leagues=dict(ProviderEntityLink.objects.filter(
        provider=bsd,entity_type="tournament",is_verified=True,
        decision="accepted",canonical_content_type=tct
    ).values_list("external_id","canonical_object_id"))
    teams={r.external_id:r for r in ProviderEntityLink.objects.filter(
        provider=bsd,entity_type="team").iterator(chunk_size=2000)}
    fixed={sid:r.canonical_object_id for sid,r in teams.items() if r.is_verified
        and r.decision=="accepted" and r.canonical_content_type_id==ct.pk}
    api={x.team_id:x.team for x in ExternalTeamId.objects.filter(
        provider="api_football").select_related("team").iterator(chunk_size=2000)}
    index_home=defaultdict(list)
    index_away=defaultdict(list)
    qs=Match.objects.filter(tournament_id__in=set(leagues.values())
        ).values_list("id","tournament_id","home_team_id","away_team_id",
                      "start_timestamp","home_score","away_score")
    for mid,league,h,a,dt,hs,aws in qs.iterator(chunk_size=5000):
        index_home[(league,h)].append((mid,dt,hs,aws,a))
        index_away[(league,a)].append((mid,dt,hs,aws,h))
    proof=defaultdict(lambda:defaultdict(set))
    stats=Counter()
    evs=ProviderEntityLink.objects.filter(provider=bsd,entity_type="match"
        ).values_list("external_id","evidence")
    for native_match,ev in evs.iterator(chunk_size=5000):
        if not isinstance(ev,dict):continue
        league=leagues.get(str(ev.get("league_id") or ""))
        if league is None:continue
        home=str(ev.get("home_team_id") or "")
        away=str(ev.get("away_team_id") or "")
        h=fixed.get(home);a=fixed.get(away)
        if (h is None)==(a is None):continue
        if str(ev.get("status") or "").lower() not in (
            "finished","ft","afterpenalties","afterextratime"):continue
        sh,sa=ev.get("home_score"),ev.get("away_score")
        if not (str(sh).isdigit() and str(sa).isdigit()):continue
        dt=parse_dt(ev.get("kickoff"))
        if dt is None:continue
        source={"when":dt,"score":(int(sh),int(sa))}
        sid=away if h is not None else home
        if sid not in teams or sid in fixed:continue
        matches=index_home.get((league,h),()) if h is not None else index_away.get((league,a),())
        found=unique_candidate(source,matches)
        if found is None:continue
        mid,cid=found
        if cid not in api:continue
        if category_conflict(teams[sid].external_name,"",api[cid]):continue
        proof[sid][cid].add(str(mid))
        stats["single_fixture_proofs"]+=1
    proposed=strong_links(proof,set(fixed.values()),set(api))
    result=[]
    for sid,cid in proposed.items():
        r=teams[sid]
        if r.is_verified or r.decision in ("ambiguous","rejected"):continue
        if r.canonical_object_id is not None and (
            r.canonical_content_type_id!=ct.pk or r.canonical_object_id!=cid):
            stats["preclaim_conflict"]+=1
            continue
        result.append((r.pk,sid,cid))
    result.sort()
    stats["ready"]=len(result)
    stats["remaining_before"]=len(teams)-len(fixed)
    return result,dict(stats)

class Command(BaseCommand):
    help="One strongly verified fixture recovers last club identity, offline"
    def add_arguments(self,p):
        p.add_argument("--apply",action="store_true")
        p.add_argument("--expected-count",type=int)
    def handle(self,*args,**o):
        ready,stats=plan()
        self.stdout.write("LAST_CLUBS "+repr(stats))
        self.stdout.write("READY_COUNT="+str(len(ready)))
        if not o["apply"]:
            self.stdout.write("MODE=PREVIEW HTTP=0 DB_WRITES=0 VPS=UNTOUCHED")
            return
        if not ready or o["expected_count"]!=len(ready):
            raise CommandError("Exact nonempty count required")
        bsd=Provider.objects.get(slug="bsd_football")
        ct=ContentType.objects.get_for_model(Team)
        with transaction.atomic():
            Provider.objects.select_for_update().get(pk=bsd.pk)
            if plan()[0]!=ready:raise CommandError("Source state changed")
            for pk,sid,cid in ready:
                row=ProviderEntityLink.objects.select_for_update().get(pk=pk)
                if row.is_verified or row.decision in ("rejected","ambiguous"):
                    raise CommandError("Concurrent change")
                if row.canonical_object_id is not None and (
                    row.canonical_content_type_id!=ct.pk or row.canonical_object_id!=cid):
                    raise CommandError("Conflicting prior claim")
                if ProviderEntityLink.objects.filter(
                    provider=bsd,entity_type="team",is_verified=True,
                    decision="accepted",canonical_content_type=ct,
                    canonical_object_id=cid).exclude(pk=pk).exists():
                    raise CommandError("Reverse collision")
                row.canonical_content_type=ct
                row.canonical_object_id=cid
                row.is_verified=True
                row.decision="accepted"
                row.resolution_method="provider_id"
                row.confidence=0.99
                row.evidence={**(row.evidence or {}),
                    "verified_rule":"unique_same_tournament_known_opponent_120s_final_score_v1"}
                row.save()
        self.stdout.write("NEW_CLUBS="+str(len(ready))+" HTTP=0 VPS=UNTOUCHED")
