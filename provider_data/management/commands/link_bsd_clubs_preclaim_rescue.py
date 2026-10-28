"""Resolve existing BSD team preclaims from safe fixture links and official aliases.

Only saved BSD/ API evidence.  Two independent SAFE verified fixtures
with one identical team target are stronger than fuzzy text; one verified
official-tournament appearance plus a distinctive exact club core can
corroborate a preclaim.  No friendship-only evidence, no API requests.
"""
from collections import Counter, defaultdict
from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from football.models import Match, Team, Tournament, ExternalTeamId
from provider_data.models import Provider, ProviderEntityLink, ProviderMatchLink
from provider_data.management.commands.link_bsd_clubs_core_alias import (
    exact_core, is_friendly,
)
from provider_data.services.bsd_team_first_identity import category_conflict


def verify_preclaim(preclaim, proof_targets, distinct_fixture_ids,
                    official_participant, aliases_equal):
    """Fail closed on contradictions; no fuzzy threshold-based confirmation."""
    if preclaim is None:
        return None
    if proof_targets and proof_targets != {preclaim}:
        return None
    if len(distinct_fixture_ids) >= 2 and proof_targets == {preclaim}:
        return "two_verified_safe_official_fixtures"
    if official_participant and aliases_equal:
        return "distinctive_official_name_core_and_preclaim"
    return None


def plan():
    bsd=Provider.objects.get(slug="bsd_football")
    ct=ContentType.objects.get_for_model(Team)
    tct=ContentType.objects.get_for_model(Tournament)
    official={str(r.external_id):r.canonical_object_id
        for r in ProviderEntityLink.objects.filter(
            provider=bsd,entity_type="tournament",is_verified=True,
            decision="accepted",canonical_content_type=tct
        ).iterator(chunk_size=500) if not is_friendly(r.external_name)}
    official_ids=set(official.values())
    teams={str(r.external_id):r for r in ProviderEntityLink.objects.filter(
        provider=bsd,entity_type="team").iterator(chunk_size=3000)}
    fixed={sid:r.canonical_object_id for sid,r in teams.items()
        if r.is_verified and r.decision=="accepted" and
        r.canonical_content_type_id==ct.pk}
    owned=set(fixed.values())
    api={item.team_id:item.team for item in ExternalTeamId.objects.filter(
        provider="api_football").select_related("team").iterator(chunk_size=3000)}
    # Saved official canonical memberships. No season completeness assumptions.
    participants=defaultdict(set)
    for league,home,away in Match.objects.filter(
        tournament_id__in=official_ids).values_list(
        "tournament_id","home_team_id","away_team_id"
    ).iterator(chunk_size=5000):
        participants[league].update((home,away))
    # Native source membership in official tournaments, regardless of season.
    source_membership=defaultdict(set)
    for ev in ProviderEntityLink.objects.filter(
        provider=bsd,entity_type="match").values_list(
        "evidence",flat=True).iterator(chunk_size=5000):
        if not isinstance(ev,dict):continue
        lid=official.get(str(ev.get("league_id") or ""))
        if lid is None:continue
        for col in ("home_team_id","away_team_id"):
            sid=str(ev.get(col) or "")
            if sid in teams:source_membership[sid].add(lid)
    # Verified safe fixture graph is independent of unverified identity links.
    proofs=defaultdict(lambda:defaultdict(set))
    for external,home,away,canonical_home,canonical_away,league,mid in (
        ProviderMatchLink.objects.filter(
            provider=bsd,is_safe=True,is_verified=True,
            match__tournament_id__in=official_ids
        ).values_list("external_match_id","external_home_team_id",
            "external_away_team_id","match__home_team_id",
            "match__away_team_id","match__tournament_id","match_id"
        ).iterator(chunk_size=5000)):
        for sid,cid in ((str(home or ""),canonical_home),
                        (str(away or ""),canonical_away)):
            if sid in teams and cid:
                proofs[sid][cid].add(mid)
    stats=Counter()
    proposals={}
    for sid,row in teams.items():
        if sid in fixed or row.is_verified or row.decision in ("rejected","ambiguous"):
            continue
        if row.canonical_object_id is None:
            stats["without_preclaim"]+=1
            continue
        if row.canonical_content_type_id!=ct.pk:
            stats["wrong_preclaim_type"]+=1
            continue
        cid=row.canonical_object_id
        if cid in owned or cid not in api:
            stats["owned_or_not_api_native"]+=1
            continue
        target=api[cid]
        if category_conflict(row.external_name,"",target):
            stats["category_conflict"]+=1
            continue
        group=proofs.get(sid,{})
        proof_targets=set(group)
        official_participant=any(
            cid in participants.get(lid,set())
            for lid in source_membership.get(sid,set()))
        same_core=bool(
            exact_core(row.external_name,target.name) or
            (target.short_name and exact_core(row.external_name,target.short_name)))
        method=verify_preclaim(
            cid,proof_targets,set(group.get(cid,set())),
            official_participant,same_core)
        if method is None:
            if proof_targets and proof_targets!={cid}:
                stats["contradictory_safe_fixtures"]+=1
            else:
                stats["insufficient_evidence"]+=1
            continue
        proposals[sid]=(cid,method,len(group.get(cid,set())))
    rev=Counter(c for c,_,_ in proposals.values())
    ready=[]
    for sid,(cid,method,n) in proposals.items():
        if rev[cid]!=1:
            stats["reverse_collision"]+=1
            continue
        r=teams[sid]
        ready.append((r.pk,sid,cid,method,n,r.external_name,api[cid].name))
        stats[method]+=1
    ready.sort()
    stats["ready"]=len(ready)
    stats["unresolved_before"]=len(teams)-len(fixed)
    return ready,dict(stats)


class Command(BaseCommand):
    help="Verify preclaimed club IDs using SAFE official fixtures or distinctive aliases"
    def add_arguments(self,p):
        p.add_argument("--apply",action="store_true")
        p.add_argument("--expected-count",type=int)
    def handle(self,*args,**o):
        ready,stats=plan()
        self.stdout.write("BSD_PRECLAIM_RESCUE "+repr(stats))
        self.stdout.write("READY_COUNT="+str(len(ready)))
        for pk,sid,cid,method,n,src,dst in ready[:80]:
            self.stdout.write("BSD="+sid+" "+src+" => "+str(cid)+" "+dst+
                " | METHOD="+method+" FIXTURES="+str(n))
        if not o["apply"]:
            self.stdout.write("MODE=PREVIEW HTTP=0 DB_WRITES=0 VPS=UNTOUCHED")
            return
        if not ready or o["expected_count"]!=len(ready):
            raise CommandError("Exact nonempty preview count required")
        bsd=Provider.objects.get(slug="bsd_football")
        ct=ContentType.objects.get_for_model(Team)
        with transaction.atomic():
            Provider.objects.select_for_update().get(pk=bsd.pk)
            if plan()[0]!=ready:
                raise CommandError("Stale identity candidates")
            occupied=set(ProviderEntityLink.objects.filter(
                provider=bsd,entity_type="team",decision="accepted",
                is_verified=True,canonical_content_type=ct
            ).values_list("canonical_object_id",flat=True))
            for pk,sid,cid,method,n,src,dst in ready:
                row=ProviderEntityLink.objects.select_for_update().get(pk=pk)
                if (cid in occupied or row.is_verified or row.decision in (
                    "rejected","ambiguous") or row.canonical_content_type_id!=ct.pk
                    or row.canonical_object_id!=cid):
                    raise CommandError("Conflicting identity ownership")
                row.is_verified=True
                row.decision="accepted"
                row.resolution_method="provider_id"
                row.confidence=0.99
                row.evidence={**(row.evidence or {}),
                    "verified_rule":"bsd_existing_preclaim_official_evidence_v1",
                    "independent_proof":method,"safe_fixtures":n}
                row.save()
                occupied.add(cid)
        self.stdout.write("NEW_CLUBS="+str(len(ready))+" HTTP=0 VPS=UNTOUCHED")
