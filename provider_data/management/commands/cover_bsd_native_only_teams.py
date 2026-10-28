"""Complete canonical BSD club coverage without inventing API-Football IDs.

Unmatched BSD clubs receive their own canonical Team, tagged BSD-native.
Existing verified cross-provider links are never modified. Such native-only
rows are intentionally NOT described as cross-provider verified.
"""
from collections import Counter, defaultdict
from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from football.models import Team, ExternalTeamId
from provider_data.models import Provider, ProviderEntityLink

MARKER="bsd_native_only_registry_v1"

def plan():
    bsd=Provider.objects.get(slug="bsd_football")
    ct=ContentType.objects.get_for_model(Team)
    rows=list(ProviderEntityLink.objects.filter(
        provider=bsd,entity_type="team").order_by("pk"))
    pending=[]
    stats=Counter()
    for row in rows:
        if row.is_verified and row.decision=="accepted":
            stats["cross_provider_verified"]+=1
            continue
        if row.decision in ("rejected","ambiguous") or row.is_verified:
            stats["blocked"]+=1
            continue
        if row.canonical_object_id is not None:
            stats["already_preclaimed"]+=1
            continue
        if not row.external_name.strip():
            stats["unnamed"]+=1
            continue
        pending.append((row.pk,row.external_id,row.external_name))
    stats["native_only_ready"]=len(pending)
    stats["source_total"]=len(rows)
    return pending,dict(stats)

class Command(BaseCommand):
    help="Cover BSD teams absent from API with explicitly BSD-native-only canonical teams."
    def add_arguments(self,p):
        p.add_argument("--apply",action="store_true")
        p.add_argument("--expected-count",type=int)
    def handle(self,*args,**opts):
        ready,stats=plan()
        self.stdout.write("BSD_NATIVE_TEAM_COVERAGE "+repr(stats))
        self.stdout.write("READY_COUNT="+str(len(ready)))
        if not opts["apply"]:
            self.stdout.write("MODE=PREVIEW HTTP=0 DB_WRITES=0 VPS=UNTOUCHED")
            return
        if not ready or opts["expected_count"]!=len(ready):
            raise CommandError("Expected exact nonempty preview required")
        bsd=Provider.objects.get(slug="bsd_football")
        ct=ContentType.objects.get_for_model(Team)
        with transaction.atomic():
            Provider.objects.select_for_update().get(pk=bsd.pk)
            current,_=plan()
            if current!=ready:raise CommandError("Stale plan")
            created=0
            for pk,sid,name in ready:
                row=ProviderEntityLink.objects.select_for_update().get(pk=pk)
                if row.is_verified or row.canonical_object_id is not None or row.decision in ("rejected","ambiguous"):
                    raise CommandError("Concurrent claim")
                team=Team.objects.create(name=name,raw_data={
                    "source":"bsd_football",
                    "bsd_external_id":sid,
                    "identity_status":"native_only_unmatched_to_api_football",
                })
                row.canonical_content_type=ct
                row.canonical_object_id=team.pk
                row.evidence={**(row.evidence or {}),"native_only_rule":MARKER,
                              "api_football_equivalent":"not_established"}
                # Do not set is_verified: this is NOT an API ↔ BSD match.
                row.save()
                created+=1
        self.stdout.write("BSD_NATIVE_TEAMS_CREATED="+str(created)+
                          " CROSS_PROVIDER_VERIFIED_UNCHANGED=1 HTTP=0 VPS=UNTOUCHED")
