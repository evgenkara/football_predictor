"""Promote seasons and teams under verified BSD tournament identities, offline.

Season proof: native parent BSD tournament and exact season label in canonical
tournament. Team proof: >=2 preverified provider fixtures with consistent
oriented source club IDs. Never derive club identity from kickoff alone.
"""
from collections import Counter, defaultdict

from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from football.models import Season, Team, Tournament, ExternalTeamId
from provider_data.models import Provider, ProviderEntityLink, ProviderMatchLink
from provider_data.services.bsd_team_first_identity import exact_name


def unique_targets(proposals):
    result = {}
    reverse = defaultdict(set)
    for sid, targets in proposals.items():
        if len(targets) != 1:
            continue
        target = next(iter(targets))
        reverse[target].add(sid)
        result[sid] = target
    return {sid:target for sid,target in result.items() if len(reverse[target]) == 1}


def season_year(name):
    """Require exact normalized season label, no risky 2024 ↔ 2024/25 folding."""
    return exact_name(name)


def find_candidates():
    bsd = Provider.objects.get(slug="bsd_football")
    tct = ContentType.objects.get_for_model(Tournament)
    sct = ContentType.objects.get_for_model(Season)
    team_ct = ContentType.objects.get_for_model(Team)
    verified_leagues = dict(ProviderEntityLink.objects.filter(
        provider=bsd,entity_type="tournament",is_verified=True,decision="accepted",
        canonical_content_type=tct,canonical_object_id__isnull=False
    ).values_list("external_id","canonical_object_id"))
    season_names = defaultdict(set)
    for pk,tid,name in Season.objects.filter(
        tournament_id__in=set(verified_leagues.values())
    ).values_list("pk","tournament_id","name").iterator(chunk_size=1000):
        if season_year(name):
            season_names[(tid,season_year(name))].add(pk)
    raw_seasons=list(ProviderEntityLink.objects.filter(
        provider=bsd,entity_type="season"
    ).order_by("pk"))
    season_proposals=defaultdict(set)
    for row in raw_seasons:
        tid=verified_leagues.get(row.parent_external_id)
        if tid and season_year(row.external_name):
            season_proposals[row.pk].update(season_names.get((tid,season_year(row.external_name)),set()))
    season_unique=unique_targets(season_proposals)
    # Two verified different fixtures with the SAME source/native team ID
    # and canonical home/away side. Source side is explicit in ProviderMatchLink.
    match_links=ProviderMatchLink.objects.filter(
        provider=bsd,is_safe=True,is_verified=True
    ).values_list("external_match_id","external_home_team_id","external_away_team_id",
                  "match__home_team_id","match__away_team_id","match__tournament_id")
    support=defaultdict(lambda:defaultdict(set))
    conflicts=set()
    for mid,home,away,hid,aid,tid in match_links.iterator(chunk_size=1000):
        if tid not in set(verified_leagues.values()):
            continue
        if home and hid:
            support[home][hid].add(mid)
        if away and aid:
            support[away][aid].add(mid)
    teams=list(ProviderEntityLink.objects.filter(
        provider=bsd,entity_type="team"
    ).order_by("pk"))
    verified_api_teams=set(ExternalTeamId.objects.filter(
        provider="api_football").values_list("team_id",flat=True))
    team_proposals=defaultdict(set)
    for row in teams:
        for tid,matches in support.get(row.external_id,{}).items():
            if tid in verified_api_teams and len(matches)>=2:
                team_proposals[row.pk].add(tid)
    team_unique=unique_targets(team_proposals)
    result=[]
    reasons=Counter()
    for kind,rows,choices,ct in (
        ("season",raw_seasons,season_unique,sct),
        ("team",teams,team_unique,team_ct)
    ):
        existing = {r.canonical_object_id for r in rows if r.is_verified and
                    r.decision=="accepted" and r.canonical_content_type_id==ct.pk}
        for row in rows:
            if row.is_verified:
                reasons[kind+"_already_verified"]+=1
                continue
            target=choices.get(row.pk)
            if target is None:
                reasons[kind+"_unresolved"]+=1
                continue
            if row.decision in ("rejected","ambiguous") or (
                row.canonical_object_id is not None and (
                    row.canonical_content_type_id!=ct.pk or row.canonical_object_id!=target
                )
            ) or target in existing:
                reasons[kind+"_conflict"]+=1
                continue
            result.append((kind,row.pk,row.external_id,target))
            reasons[kind+"_ready"]+=1
    return sorted(result),dict(reasons)


class Command(BaseCommand):
    help="Offline season + verified-match anchored club identities"

    def add_arguments(self,parser):
        parser.add_argument("--apply",action="store_true")
        parser.add_argument("--expected-count",type=int)

    def handle(self,*args,**opts):
        candidates,stats=find_candidates()
        self.stdout.write("SEASON_TEAM "+repr(stats))
        self.stdout.write("READY_COUNT="+str(len(candidates)))
        if not opts["apply"]:
            self.stdout.write("MODE=PREVIEW HTTP=0 DB_WRITES=0 VPS=UNTOUCHED")
            return
        if not candidates or opts["expected_count"]!=len(candidates):
            raise CommandError("Explicit exact preview count required")
        bsd=Provider.objects.get(slug="bsd_football")
        with transaction.atomic():
            Provider.objects.select_for_update().get(pk=bsd.pk)
            fresh,_=find_candidates()
            if fresh!=candidates:
                raise CommandError("Source evidence changed; rollback")
            for kind,pk,sid,target in fresh:
                row=ProviderEntityLink.objects.select_for_update().get(pk=pk)
                ct=ContentType.objects.get_for_model(Season if kind=="season" else Team)
                if row.is_verified or row.decision in ("rejected","ambiguous") or (
                    row.canonical_object_id is not None and (
                        row.canonical_content_type_id!=ct.pk or
                        row.canonical_object_id!=target
                    )
                ):
                    raise CommandError("Concurrent identity conflict")
                if ProviderEntityLink.objects.filter(
                    provider=bsd,entity_type=kind,decision="accepted",is_verified=True,
                    canonical_content_type=ct,canonical_object_id=target
                ).exclude(pk=pk).exists():
                    raise CommandError("Reverse verified conflict")
                row.canonical_content_type=ct
                row.canonical_object_id=target
                row.decision="accepted"
                row.is_verified=True
                row.resolution_method="provider_id"
                row.confidence=1.0
                row.evidence={**(row.evidence or {}),"verified_rule":
                              "parent_exact_season_v1" if kind=="season" else "two_verified_fixtures_team_v1"}
                row.save()
        self.stdout.write("LINKED="+str(len(candidates))+" HTTP=0 VPS=UNTOUCHED")
