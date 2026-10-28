"""Recover BSD clubs from independently identified one-anchor matches.

Verified club+league+kickoff+FT score selects a unique canonical fixture.
Its opposite side suggests an unknown BSD club. Require two distinct
fixtures and distinct already verified opponents; fail closed on conflicts.
Offline local DB only; all BSD seasons are in scope.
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


def unique_anchor_fixture(source, candidates):
    """Candidates already restricted to tournament and known home/away team."""
    when=source["when"]
    score=source["score"]
    found=[]
    for mid,dt,hs,aws,unknown in candidates:
        if dt is None or abs((dt-when).total_seconds())>7200:
            continue
        # Require independently observed FINAL score on both sources.
        if score!=(hs,aws):
            continue
        found.append((mid,unknown))
    return found[0] if len(found)==1 else None


def assignments(proofs, existing, api_targets):
    """Contradictions veto, two different fixtures and two anchors mandatory."""
    reverse=defaultdict(set)
    proposed={}
    for sid, choices in proofs.items():
        if len(choices)!=1:
            continue
        target, fixture_anchors=next(iter(choices.items()))
        if target not in api_targets or target in existing.values():
            continue
        if len({x[0] for x in fixture_anchors})<2:
            continue
        if len({x[1] for x in fixture_anchors})<2:
            continue
        proposed[sid]=target
        reverse[target].add(sid)
    return {sid:tid for sid,tid in proposed.items() if len(reverse[tid])==1}


def plan():
    bsd=Provider.objects.get(slug="bsd_football")
    ct=ContentType.objects.get_for_model(Team)
    tct=ContentType.objects.get_for_model(Tournament)
    leagues=dict(ProviderEntityLink.objects.filter(
        provider=bsd,entity_type="tournament",is_verified=True,
        decision="accepted",canonical_content_type=tct
    ).values_list("external_id","canonical_object_id"))
    verified=dict(ProviderEntityLink.objects.filter(
        provider=bsd,entity_type="team",is_verified=True,
        decision="accepted",canonical_content_type=ct
    ).values_list("external_id","canonical_object_id"))
    rows={r.external_id:r for r in ProviderEntityLink.objects.filter(
        provider=bsd,entity_type="team"
    ).iterator(chunk_size=2000)}
    canonical={}
    for item in ExternalTeamId.objects.filter(provider="api_football").select_related("team").iterator(chunk_size=2000):
        canonical[item.team_id]=item.team
    # Index by verified anchor side and league, not only by date.
    by_home=defaultdict(list)
    by_away=defaultdict(list)
    q=Match.objects.filter(tournament_id__in=set(leagues.values())
        ).values_list("id","tournament_id","home_team_id","away_team_id",
                      "start_timestamp","home_score","away_score")
    for mid,tid,h,a,when,hs,aws in q.iterator(chunk_size=5000):
        by_home[(tid,h)].append((mid,when,hs,aws,a))
        by_away[(tid,a)].append((mid,when,hs,aws,h))
    proofs=defaultdict(lambda:defaultdict(set))
    stats=Counter()
    raw=ProviderEntityLink.objects.filter(
        provider=bsd,entity_type="match"
    ).values_list("evidence",flat=True)
    for ev in raw.iterator(chunk_size=5000):
        if not isinstance(ev,dict):continue
        league=leagues.get(str(ev.get("league_id") or ""))
        if not league:continue
        home=str(ev.get("home_team_id") or "")
        away=str(ev.get("away_team_id") or "")
        if not home or not away or home==away:continue
        anchor_home=verified.get(home)
        anchor_away=verified.get(away)
        if (anchor_home is None)==(anchor_away is None):continue
        status=str(ev.get("status") or "").lower()
        if status not in ("finished","ft","afterpenalties","afterextratime"):
            continue
        sh,sa=ev.get("home_score"),ev.get("away_score")
        if not str(sh).isdigit() or not str(sa).isdigit():continue
        when=parse_dt(ev.get("kickoff"))
        if when is None:continue
        src={"when":when,"score":(int(sh),int(sa))}
        if anchor_home is not None:
            sid=away
            candidates=by_home.get((league,anchor_home),())
            anchor=anchor_home
        else:
            sid=home
            candidates=by_away.get((league,anchor_away),())
            anchor=anchor_away
        if sid not in rows or sid in verified:continue
        # Restrict canonical candidate lookup to a narrow window in memory.
        found=unique_anchor_fixture(src,candidates)
        if found is None:
            stats["no_unique_one_anchor_fixture"]+=1
            continue
        mid,target=found
        team=canonical.get(target)
        if team is None:continue
        row=rows[sid]
        if category_conflict(row.external_name,"",team):
            stats["team_category_conflict"]+=1
            continue
        proofs[sid][target].add((mid,anchor))
        stats["one_anchor_evidence"]+=1
    proposed=assignments(proofs,verified,set(canonical))
    ready=[]
    for sid,cid in proposed.items():
        row=rows[sid]
        if row.is_verified or row.decision in ("rejected","ambiguous"):
            continue
        if row.canonical_object_id is not None and (
            row.canonical_content_type_id!=ct.pk or row.canonical_object_id!=cid):
            stats["preclaim_conflict"]+=1
            continue
        ready.append((row.pk,sid,cid))
    ready.sort()
    stats["ready"]=len(ready)
    stats["verified_before"]=len(verified)
    stats["source_teams"]=len(rows)
    return ready,dict(stats)


class Command(BaseCommand):
    help="Recover clubs by one existing verified club + unique FT fixture, two independent opponents"
    def add_arguments(self,parser):
        parser.add_argument("--apply",action="store_true")
        parser.add_argument("--expected-count",type=int)
    def handle(self,*args,**options):
        ready,stats=plan()
        self.stdout.write("ONE_ANCHOR_CLUBS "+repr(stats))
        self.stdout.write("READY_COUNT="+str(len(ready)))
        if not options["apply"]:
            self.stdout.write("MODE=PREVIEW HTTP=0 DB_WRITES=0 VPS=UNTOUCHED")
            return
        if not ready or options["expected_count"]!=len(ready):
            raise CommandError("Exact nonempty preview count required")
        bsd=Provider.objects.get(slug="bsd_football")
        ct=ContentType.objects.get_for_model(Team)
        with transaction.atomic():
            Provider.objects.select_for_update().get(pk=bsd.pk)
            fresh,_=plan()
            if fresh!=ready:raise CommandError("Candidate set changed")
            for pk,sid,cid in fresh:
                row=ProviderEntityLink.objects.select_for_update().get(pk=pk)
                if row.is_verified or row.decision in ("ambiguous","rejected"):
                    raise CommandError("Concurrent change")
                if row.canonical_object_id is not None and (
                    row.canonical_content_type_id!=ct.pk or row.canonical_object_id!=cid):
                    raise CommandError("Conflicting existing claim")
                if ProviderEntityLink.objects.filter(
                    provider=bsd,entity_type="team",is_verified=True,decision="accepted",
                    canonical_content_type=ct,canonical_object_id=cid
                ).exclude(pk=pk).exists():
                    raise CommandError("Reverse verified ownership conflict")
                row.canonical_content_type=ct
                row.canonical_object_id=cid
                row.is_verified=True
                row.decision="accepted"
                row.resolution_method="provider_id"
                row.confidence=1.0
                row.evidence={**(row.evidence or {}),
                    "verified_rule":"one_verified_anchor_two_distinct_ft_opponents_v1"}
                row.save()
        self.stdout.write("NEW_CLUBS="+str(len(ready))+" HTTP=0 VPS=UNTOUCHED")
