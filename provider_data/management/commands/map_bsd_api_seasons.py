"""Map all BSD seasons to API-Football (league_id, year) using saved /leagues.

Every BSD season gets a disposition in its existing registry evidence.
No fabricated API seasons. A pair is VERIFIED only where the source
season years and provider schedule dates agree; nonmatches remain BSD-only.
"""
import re
from collections import Counter, defaultdict
from datetime import date
from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from football.models import ExternalTournamentId, Season, Tournament
from provider_data.archive_models import ProviderArchiveEntityObservation
from provider_data.models import Provider, ProviderEntityLink

SPAN = re.compile(r"(?<!\d)(\d{2,4})\s*[/\-]\s*(\d{2,4})(?!\d)")
SINGLE = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)")
SPECIAL = {"536"}  # CONCACAF Nations League: API label year differs from kickoff.


def expand_year(value, reference=None):
    v = int(value)
    if len(str(value)) == 4:
        return v
    if reference is not None:
        return (reference // 100) * 100 + v + (100 if v < reference % 100 - 50 else 0)
    return 2000 + v if v <= 40 else 1900 + v


def bsd_period(label):
    spans = SPAN.findall(label or "")
    if spans:
        first,last=spans[-1]
        start=expand_year(first)
        end=expand_year(last,start)
        if end < start or end > start+2:
            return None
        return (start,end)
    years=SINGLE.findall(label or "")
    if len(years)==1:
        y=int(years[0])
        return (y,y)
    return None


def classify(period, native_seasons, league_id):
    if period is None:
        return "unparsed", None
    if not native_seasons:
        return "no_api_seasons", None
    a,b=period
    options=[]
    for year, start, end in native_seasons:
        if not isinstance(year,int):
            continue
        # Prefer provider's true calendar boundaries over its year label.
        start_year = start.year if start else year
        end_year = end.year if end else year
        if a==b and year==a and start_year==a:
            options.append((year,"calendar"))
        elif a!=b and start_year==a and end_year==b:
            options.append((year,"calendar"))
    unique={year for year,why in options}
    if len(unique)==1:
        return "matched",next(iter(unique))
    if len(unique)>1:
        return "ambiguous",None
    # API seasons missing historic years stay BSD-only, not guessed.
    return "no_api_equivalent",None


def saved_api_seasons(provider):
    raw=defaultdict(set)
    q=ProviderArchiveEntityObservation.objects.filter(
        provider=provider,receipt__endpoint="/leagues",receipt__http_status=200
    ).values_list("data",flat=True)
    for data in q.iterator(chunk_size=1000):
        if not isinstance(data,dict):continue
        league=data.get("league")
        if not isinstance(league,dict) or league.get("id") is None:continue
        lid=str(league["id"])
        for s in data.get("seasons",[]) if isinstance(data.get("seasons"),list) else []:
            if not isinstance(s,dict):continue
            y=s.get("year")
            if type(y) is not int:continue
            try:
                start=date.fromisoformat(s["start"][:10]) if isinstance(s.get("start"),str) else None
                end=date.fromisoformat(s["end"][:10]) if isinstance(s.get("end"),str) else None
            except ValueError:
                continue
            raw[lid].add((y,start,end))
    # If a provider changed dates for the same season, do not silently choose.
    result={}
    for lid,entries in raw.items():
        years=defaultdict(set)
        for y,start,end in entries:years[y].add((start,end))
        result[lid]=[(y,*next(iter(dates))) for y,dates in years.items() if len(dates)==1]
    return result


def build_plan():
    bsd=Provider.objects.get(slug="bsd_football")
    api=Provider.objects.get(slug="api_football")
    tct=ContentType.objects.get_for_model(Tournament)
    verified=dict(ProviderEntityLink.objects.filter(
        provider=bsd,entity_type="tournament",decision="accepted",is_verified=True,
        canonical_content_type=tct
    ).values_list("external_id","canonical_object_id"))
    native_ids=dict(ExternalTournamentId.objects.filter(provider="api_football")
                    .values_list("tournament_id","external_id"))
    seasons=saved_api_seasons(api)
    plan=[]
    counts=Counter()
    rows=ProviderEntityLink.objects.filter(provider=bsd,entity_type="season").order_by("pk")
    for row in rows.iterator(chunk_size=1000):
        tournament=verified.get(row.parent_external_id)
        if not tournament or tournament not in native_ids:
            status,year="no_verified_parent",None
            api_lid=None
        else:
            api_lid=str(native_ids[tournament])
            status,year=classify(bsd_period(row.external_name),seasons.get(api_lid,[]),api_lid)
        if row.decision in ("rejected","ambiguous"):
            status,year="blocked",None
        if row.is_verified and status!="matched":
            status,year="existing_verified_preserved",None
        plan.append((row.pk,row.external_id,tournament,api_lid,status,year))
        counts[status]+=1
    # Ensure reciprocal uniqueness BEFORE any writes.
    reverse=Counter((tid,lid,year) for _,_,tid,lid,status,year in plan if status=="matched")
    safe=[]
    for pk,sid,tid,lid,status,year in plan:
        if status=="matched" and reverse[(tid,lid,year)]>1:
            counts["matched"]-=1
            counts["duplicate_api_season"]+=1
            status="duplicate_api_season"
            year=None
        safe.append((pk,sid,tid,lid,status,year))
    counts["total"]=len(safe)
    return safe,dict(counts)


class Command(BaseCommand):
    help="Map every BSD season to API (league_id,year) or mark as BSD-only."

    def add_arguments(self,parser):
        parser.add_argument("--apply",action="store_true")
        parser.add_argument("--expected-total",type=int)

    def handle(self,*args,**opts):
        plan,counts=build_plan()
        self.stdout.write("BSD_SEASONS "+repr(counts))
        for _,sid,tid,lid,status,year in plan:
            if status in ("ambiguous","unparsed","no_verified_parent","blocked"):
                self.stdout.write("REVIEW BSD=%s STATUS=%s API_LEAGUE=%s" %(sid,status,lid))
        if not opts["apply"]:
            self.stdout.write("MODE=PREVIEW HTTP=0 DB_WRITES=0 VPS=UNTOUCHED")
            return
        if opts["expected_total"]!=len(plan) or not plan:
            raise CommandError("Exact expected total required")
        bsd=Provider.objects.get(slug="bsd_football")
        sct=ContentType.objects.get_for_model(Season)
        with transaction.atomic():
            Provider.objects.select_for_update().get(pk=bsd.pk)
            fresh,_=build_plan()
            if fresh!=plan:
                raise CommandError("Season sources changed")
            existing={(s.tournament_id,s.name):s for s in Season.objects.filter(
                tournament_id__in={r[2] for r in plan if r[2]}
            )}
            claimed=set(ProviderEntityLink.objects.filter(
                provider=bsd,entity_type="season",is_verified=True,
                canonical_content_type=sct,canonical_object_id__isnull=False
            ).values_list("canonical_object_id",flat=True))
            for pk,sid,tid,lid,status,year in plan:
                row=ProviderEntityLink.objects.select_for_update().get(pk=pk)
                e=dict(row.evidence or {})
                e["api_season_mapping_v1"]={"status":status,
                    "api_league_id":lid,"api_season_year":year,
                    "bsd_season_id":sid}
                if status=="matched" and not row.is_verified:
                    key=(tid,str(year))
                    season=existing.get(key)
                    if season is None:
                        season=Season.objects.create(tournament_id=tid,name=str(year),
                            raw_data={"api_football":{"league_id":lid,"year":year}})
                        existing[key]=season
                    if season.pk in claimed:
                        raise CommandError("Two BSD seasons claim same API season")
                    if row.canonical_object_id is not None and (
                        row.canonical_content_type_id!=sct.pk or
                        row.canonical_object_id!=season.pk):
                        raise CommandError("Existing season claim conflicts")
                    row.canonical_content_type=sct
                    row.canonical_object_id=season.pk
                    row.decision="accepted"
                    row.is_verified=True
                    row.resolution_method="provider_id"
                    row.confidence=1.0
                    claimed.add(season.pk)
                row.evidence=e
                row.save()
        self.stdout.write("SEASON_MAPPING_APPLIED="+str(len(plan))+" HTTP=0 VPS=UNTOUCHED")
