"""Verified fixture-side identity propagation for BSD clubs.

A verified match directly states BSD home/away native team IDs and canonical
home/away team IDs. Reconcile both directions with no name assumptions.
"""
from collections import defaultdict, Counter
from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from football.models import Team, ExternalTeamId
from provider_data.models import Provider, ProviderEntityLink, ProviderMatchLink

def candidates_from_links(links):
    observed=defaultdict(lambda:defaultdict(set))
    for match_id, bh, ba, ch, ca in links:
        for native, canonical in ((bh,ch),(ba,ca)):
            if native and canonical:
                observed[str(native)][canonical].add(match_id)
    return {sid:next(iter(choices)) for sid,choices in observed.items()
            if len(choices)==1 and len(next(iter(choices.values())))>=2}

def prepare():
    bsd=Provider.objects.get(slug="bsd_football")
    ct=ContentType.objects.get_for_model(Team)
    rows=ProviderMatchLink.objects.filter(provider=bsd,is_safe=True,is_verified=True
        ).values_list("match_id","external_home_team_id","external_away_team_id",
                      "match__home_team_id","match__away_team_id")
    proposed=candidates_from_links(rows.iterator(chunk_size=1000))
    available=set(ExternalTeamId.objects.filter(provider="api_football",
        team_id__in=set(proposed.values())).values_list("team_id",flat=True))
    sources=list(ProviderEntityLink.objects.filter(
        provider=bsd,entity_type="team").order_by("pk"))
    verified={r.canonical_object_id for r in sources if r.is_verified and
              r.decision=="accepted" and r.canonical_content_type_id==ct.pk}
    ready=[]
    stats=Counter()
    for row in sources:
        if row.is_verified:
            stats["already_verified"]+=1
            continue
        cid=proposed.get(str(row.external_id))
        if cid is None:
            stats["no_two_consistent_verified_fixtures"]+=1
            continue
        if cid not in available or cid in verified or row.decision in ("rejected","ambiguous"):
            stats["ineligible"]+=1
            continue
        if row.canonical_object_id is not None and (
            row.canonical_content_type_id!=ct.pk or row.canonical_object_id!=cid):
            stats["existing_claim_conflict"]+=1
            continue
        ready.append((row.pk,str(row.external_id),cid))
    targets=Counter(x[2] for x in ready)
    ready=[x for x in ready if targets[x[2]]==1]
    stats["ready"]=len(ready)
    return ready,dict(stats)

class Command(BaseCommand):
    help="Verified-fixture-sided club mapping, independent of team aliases"
    def add_arguments(self,parser):
        parser.add_argument("--apply",action="store_true")
        parser.add_argument("--expected-count",type=int)
    def handle(self,*args,**opts):
        ready,stats=prepare()
        self.stdout.write("FIXTURE_TEAM "+repr(stats))
        self.stdout.write("READY_COUNT="+str(len(ready)))
        if not opts["apply"]:
            self.stdout.write("MODE=PREVIEW HTTP=0 DB_WRITES=0 VPS=UNTOUCHED")
            return
        if not ready or opts["expected_count"]!=len(ready):
            raise CommandError("Expected candidate count required")
        bsd=Provider.objects.get(slug="bsd_football")
        ct=ContentType.objects.get_for_model(Team)
        with transaction.atomic():
            Provider.objects.select_for_update().get(pk=bsd.pk)
            fresh,_=prepare()
            if fresh!=ready:raise CommandError("Candidates changed")
            for pk,sid,cid in fresh:
                row=ProviderEntityLink.objects.select_for_update().get(pk=pk)
                if row.is_verified or row.decision in ("rejected","ambiguous"):
                    raise CommandError("Concurrent conflict")
                if ProviderEntityLink.objects.filter(provider=bsd,entity_type="team",
                    decision="accepted",is_verified=True,canonical_content_type=ct,
                    canonical_object_id=cid).exclude(pk=pk).exists():
                    raise CommandError("Reverse ownership conflict")
                row.canonical_content_type=ct
                row.canonical_object_id=cid
                row.is_verified=True
                row.decision="accepted"
                row.resolution_method="provider_id"
                row.confidence=1.0
                row.evidence={**(row.evidence or {}),
                    "verified_rule":"two_existing_verified_match_sides_v1"}
                row.save()
        self.stdout.write("NEW_CLUBS="+str(len(ready))+" HTTP=0 VPS=UNTOUCHED")
