"""One-match tournaments: resolve the second team from the first.

A single API-native match and a single BSD match in the SAME tournament
and calendar year, same final score, same oriented verified club -> the other
club is identified by elimination. This does NOT assume incomplete season
fixture lists are full rosters: the tournament/year must actually have only
ONE fixture on BOTH sides. No API calls.
"""
from collections import defaultdict, Counter
from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from football.models import Match, Team, Tournament, ExternalTeamId, ExternalMatchId
from provider_data.models import Provider, ProviderEntityLink
from provider_data.management.commands.resolve_bsd_global_identity import parse_dt
from provider_data.services.bsd_team_first_identity import category_conflict

FINAL={"finished","ft","afterpenalties","afterextratime"}

def identify_single_game(bh,ba,sh,sa,ah,aa,hs,aws,fixed):
    if sh is None or sa is None or hs is None or aws is None:return None
    if (int(sh),int(sa))!=(int(hs),int(aws)):return None
    h=fixed.get(bh);a=fixed.get(ba)
    if (h is None)==(a is None):return None
    if h is not None and h==ah:return (ba,aa)
    if a is not None and a==aa:return (bh,ah)
    return None

def plan():
    bsd=Provider.objects.get(slug="bsd_football")
    tct=ContentType.objects.get_for_model(Tournament)
    ct=ContentType.objects.get_for_model(Team)
    leagues=dict(ProviderEntityLink.objects.filter(provider=bsd,
        entity_type="tournament",is_verified=True,decision="accepted",
        canonical_content_type=tct).values_list("external_id","canonical_object_id"))
    rows={row.external_id:row for row in ProviderEntityLink.objects.filter(
        provider=bsd,entity_type="team").iterator(chunk_size=3000)}
    fixed={sid:row.canonical_object_id for sid,row in rows.items()
        if row.is_verified and row.decision=="accepted" and
        row.canonical_content_type_id==ct.pk}
    api={item.team_id:item.team for item in ExternalTeamId.objects.filter(
        provider="api_football").select_related("team").iterator(chunk_size=3000)}
    api_ids=set(ExternalMatchId.objects.filter(provider="api_football"
        ).values_list("match_id",flat=True))
    native=defaultdict(list)
    for mid,tid,h,a,dt,hs,aws in Match.objects.filter(
        tournament_id__in=set(leagues.values())).values_list(
        "id","tournament_id","home_team_id","away_team_id",
        "start_timestamp","home_score","away_score"
    ).iterator(chunk_size=5000):
        if mid not in api_ids or dt is None:continue
        native[(tid,dt.year)].append((mid,h,a,hs,aws))
    source=defaultdict(list)
    for eid,ev in ProviderEntityLink.objects.filter(
        provider=bsd,entity_type="match").values_list(
        "external_id","evidence").iterator(chunk_size=5000):
        if not isinstance(ev,dict):continue
        tid=leagues.get(str(ev.get("league_id") or ""))
        if tid is None:continue
        dt=parse_dt(ev.get("kickoff"))
        if dt is None:continue
        source[(tid,dt.year)].append((str(eid),ev))
    # Guard against a poorly collected multi-match cup looking like a
    # one-match competition in just one isolated year.
    a_years=defaultdict(set);b_years=defaultdict(set)
    for (tid,year),events in native.items():
        a_years[tid].add((year,len(events)))
    for (tid,year),events in source.items():
        b_years[tid].add((year,len(events)))
    one_game_tournaments=set()
    for tid,years in a_years.items():
        b=b_years.get(tid,set())
        if (len(years)>=2 and len(b)>=2 and
            all(n==1 for year,n in years) and
            all(n==1 for year,n in b) and
            len({y for y,n in years}&{y for y,n in b})>=2):
            one_game_tournaments.add(tid)
    proposals=defaultdict(set)
    stats=Counter()
    stats["confirmed_one_game_tournaments"]=len(one_game_tournaments)
    for key,fixtures in source.items():
        if key[0] not in one_game_tournaments:continue
        if len(fixtures)!=1 or len(native.get(key,()))!=1:continue
        (sid,ev),=fixtures
        (mid,ah,aa,hs,aws),=native[key]
        if str(ev.get("status") or "").lower() not in FINAL:continue
        sh,sa=ev.get("home_score"),ev.get("away_score")
        if not(str(sh).isdigit() and str(sa).isdigit()):continue
        bh=str(ev.get("home_team_id") or "")
        ba=str(ev.get("away_team_id") or "")
        if bh not in rows or ba not in rows:continue
        try:
            found=identify_single_game(bh,ba,sh,sa,ah,aa,hs,aws,fixed)
        except (TypeError,ValueError):continue
        if found is None:continue
        b,c=found
        stats["single_game_anchor_proofs"]+=1
        if c not in api or c in fixed.values():continue
        if category_conflict(rows[b].external_name,"",api[c]):continue
        proposals[b].add((c,key,sid,mid))
    ready=[]
    for sid,proofs in proposals.items():
        targets={cid for cid,*_ in proofs}
        if len(targets)!=1:continue
        cid=next(iter(targets))
        row=rows[sid]
        if row.is_verified or row.decision in ("rejected","ambiguous"):continue
        if row.canonical_object_id is not None and (
            row.canonical_content_type_id!=ct.pk or row.canonical_object_id!=cid):
            continue
        ready.append((row.pk,sid,cid,len(proofs)))
    reverse=Counter(x[2] for x in ready)
    ready=sorted(x for x in ready if reverse[x[2]]==1)
    stats["source_single_game_groups"]=sum(len(x)==1 for x in source.values())
    stats["candidate_clubs"]=len(proposals)
    stats["ready"]=len(ready)
    return ready,dict(stats)

class Command(BaseCommand):
    help="Finish one-match annual tournament club identities by anchored elimination"
    def add_arguments(self,p):
        p.add_argument("--apply",action="store_true")
        p.add_argument("--expected-count",type=int)
    def handle(self,*args,**options):
        rows,stats=plan()
        self.stdout.write("ANNUAL_SINGLE_GAME "+repr(stats))
        self.stdout.write("READY_COUNT="+str(len(rows)))
        if not options["apply"]:
            self.stdout.write("MODE=PREVIEW HTTP=0 DB_WRITES=0 VPS=UNTOUCHED")
            return
        if not rows or options["expected_count"]!=len(rows):
            raise CommandError("Expected exact nonempty preview count")
        bsd=Provider.objects.get(slug="bsd_football")
        ct=ContentType.objects.get_for_model(Team)
        with transaction.atomic():
            Provider.objects.select_for_update().get(pk=bsd.pk)
            if plan()[0]!=rows:raise CommandError("Stale source")
            owned=set(ProviderEntityLink.objects.filter(
                provider=bsd,entity_type="team",decision="accepted",
                is_verified=True,canonical_content_type=ct
            ).values_list("canonical_object_id",flat=True))
            for pk,sid,cid,n in rows:
                row=ProviderEntityLink.objects.select_for_update().get(pk=pk)
                if row.is_verified or cid in owned or row.decision in ("rejected","ambiguous"):
                    raise CommandError("Conflicting team ownership")
                if row.canonical_object_id is not None and (
                    row.canonical_content_type_id!=ct.pk or row.canonical_object_id!=cid):
                    raise CommandError("Preclaim conflict")
                row.canonical_content_type=ct;row.canonical_object_id=cid
                row.decision="accepted";row.is_verified=True
                row.resolution_method="provider_id";row.confidence=0.99
                row.evidence={**(row.evidence or {}),
                    "verified_rule":"annual_one_game_reciprocal_fixture_anchor_v1",
                    "independent_years":n}
                row.save()
                owned.add(cid)
        self.stdout.write("NEW_CLUBS="+str(len(rows))+" HTTP=0 VPS=UNTOUCHED")
