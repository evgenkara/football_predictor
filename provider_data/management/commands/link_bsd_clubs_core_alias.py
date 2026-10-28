"""Promote independently corroborated low-score BSD club aliases.

Never lower fuzzy's global threshold blindly. Distinctive club core must be
identical after stripping ONLY generic designators; or a unique name candidate
must agree with a pre-existing canonical claim. Same verified competition,
API-native team and reciprocal unclaimed target are mandatory. Offline only.
"""
import re
import unicodedata
from collections import Counter, defaultdict
from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from football.models import Match, Team, Tournament, ExternalTeamId
from provider_data.models import Provider, ProviderEntityLink
from provider_data.management.commands.link_bsd_clubs_all_seasons import memberships
from provider_data.management.commands.link_bsd_clubs_fuzzy import similarity
from provider_data.services.bsd_team_first_identity import category_conflict

# Prefixes occur in the BSD dump even when the provider's API-native team
# name omits them. Preserve place, numbers, reserve and academy identifiers.
GENERIC={"fc","fk","cf","sc","ac","as","cd","ud","sd","rc","us",
         "sv","tsv","vfb","fsv","kfc","ssc","ec","cp","es","js",
         "ksk","afc","rcd","acl","asc","krc","kaa","fbc","pot",
         "club","football","futbol","futebol"}
SAFE_SUFFIX={"fc","fk","cf","sc","ac","club"}
AGE=re.compile(r"^(?:u[0-9]{2}|under[0-9]{2}|ii|iii|iv|b|c|[0-9])$")
TRANSLATE={"ß":"ss","æ":"ae","œ":"oe","ø":"o","ł":"l","đ":"d","ð":"d","þ":"th","ı":"i"}

def tokens(name):
    if not isinstance(name,str):return []
    text=unicodedata.normalize("NFKD",name).casefold()
    text="".join(c for c in text if not unicodedata.combining(c))
    for a,b in TRANSLATE.items():text=text.replace(a,b)
    return re.findall(r"[a-z0-9]+",text)

def club_core(name):
    parts=tokens(name)
    if len(parts)>2 and parts[0]=='1' and parts[1] in GENERIC:
        parts.pop(0)
    while len(parts)>1 and parts[0] in GENERIC:
        parts.pop(0)
    while len(parts)>1 and parts[-1] in SAFE_SUFFIX:
        parts.pop()
    return "".join(parts)

def exact_core(a,b):
    x=club_core(a);y=club_core(b)
    return len(x)>=4 and x==y

def select_unique_core(source_names,targets):
    """target records have (ID, name, short_name), no duplicate targets."""
    matches={}
    for sid,name in source_names.items():
        choices={cid for cid,n,short in targets
                 if exact_core(name,n) or (short and exact_core(name,short))}
        if len(choices)==1:
            matches[sid]=next(iter(choices))
    rev=Counter(matches.values())
    return {sid:cid for sid,cid in matches.items() if rev[cid]==1}

def is_friendly(name):
    value=(name or "").casefold()
    return "friendl" in value or "товарищ" in value

def plan():
    bsd=Provider.objects.get(slug="bsd_football")
    tct=ContentType.objects.get_for_model(Tournament)
    ct=ContentType.objects.get_for_model(Team)
    lg=dict(ProviderEntityLink.objects.filter(provider=bsd,entity_type="tournament",
        is_verified=True,decision="accepted",canonical_content_type=tct
    ).values_list("external_id","canonical_object_id"))
    friendly_ids=set(ProviderEntityLink.objects.filter(
        provider=bsd,entity_type="tournament",is_verified=True,
        decision="accepted",canonical_content_type=tct
    ).values_list("external_id","external_name"))
    friendly_ids={sid for sid,name in friendly_ids if is_friendly(name)}
    official_leagues={sid:tid for sid,tid in lg.items() if sid not in friendly_ids}
    rows={r.external_id:r for r in ProviderEntityLink.objects.filter(
        provider=bsd,entity_type="team").iterator(chunk_size=3000)}
    fixed={sid:r.canonical_object_id for sid,r in rows.items()
        if r.is_verified and r.decision=="accepted" and r.canonical_content_type_id==ct.pk}
    owned=set(fixed.values())
    api={r.team_id:r.team for r in ExternalTeamId.objects.filter(
        provider="api_football").select_related("team").iterator(chunk_size=3000)}
    source=memberships(ProviderEntityLink.objects.filter(
        provider=bsd,entity_type="match").values_list("evidence",flat=True
        ).iterator(chunk_size=5000),official_leagues)
    by_league=defaultdict(set)
    for tid,h,a in Match.objects.filter(
        tournament_id__in=set(official_leagues.values())).values_list(
        "tournament_id","home_team_id","away_team_id").iterator(chunk_size=5000):
        if h in api and h not in owned:by_league[tid].add(h)
        if a in api and a not in owned:by_league[tid].add(a)
    suggested={}
    stats=Counter()
    stats["skipped_friendly_tournaments"]=len(friendly_ids)
    for sid,row in rows.items():
        if sid in fixed or row.is_verified or row.decision in ("rejected","ambiguous"):
            continue
        ids=set().union(*(by_league.get(t,set()) for t in source.get(sid,set())))
        if not ids:
            stats["without_official_target"]+=1
            continue
        # A core-name match is stronger than a low score: it preserves the
        # distinguishing location and age/team suffixes.
        pool=[]
        for cid in ids:
            target=api[cid]
            if category_conflict(row.external_name,"",target):continue
            if not (exact_core(row.external_name,target.name) or
                    (target.short_name and exact_core(row.external_name,target.short_name))):
                continue
            if row.canonical_object_id is not None and (
                row.canonical_content_type_id!=ct.pk or row.canonical_object_id!=cid):
                continue
            pool.append(cid)
        if len(pool)!=1:
            if len(pool)>1:stats["ambiguous_core"]+=1
            continue
        cid=pool[0]
        suggested[sid]=cid
    reverse=Counter(suggested.values())
    ready=[]
    for sid,cid in suggested.items():
        if reverse[cid]!=1:
            stats["reverse_collision"]+=1
            continue
        row=rows[sid]
        ready.append((row.pk,sid,cid,row.external_name,api[cid].name,
                      round(similarity(row.external_name,api[cid].name),5)))
    ready.sort()
    stats["ready"]=len(ready)
    stats["unresolved_before"]=len(rows)-len(fixed)
    return ready,dict(stats)

class Command(BaseCommand):
    help="Promote only uniquely normalized club-name cores, no low-score guesses"
    def add_arguments(self,p):
        p.add_argument("--apply",action="store_true")
        p.add_argument("--expected-count",type=int)
    def handle(self,*args,**o):
        ready,stats=plan()
        self.stdout.write("LOW_FUZZY_CORE "+repr(stats))
        self.stdout.write("READY_COUNT="+str(len(ready)))
        for pk,sid,cid,src,target,score in ready[:80]:
            self.stdout.write("CLUB BSD="+sid+" "+src+" => CANONICAL="+str(cid)+
                " "+target+" SIMILARITY="+str(score))
        if not o["apply"]:
            self.stdout.write("MODE=PREVIEW HTTP=0 DB_WRITES=0 VPS=UNTOUCHED")
            return
        if not ready or o["expected_count"]!=len(ready):
            raise CommandError("Exact nonempty preview count required")
        bsd=Provider.objects.get(slug="bsd_football")
        ct=ContentType.objects.get_for_model(Team)
        with transaction.atomic():
            Provider.objects.select_for_update().get(pk=bsd.pk)
            fresh,_=plan()
            if fresh!=ready:raise CommandError("Stale candidates")
            owned=set(ProviderEntityLink.objects.filter(
                provider=bsd,entity_type="team",decision="accepted",
                is_verified=True,canonical_content_type=ct
            ).values_list("canonical_object_id",flat=True))
            for pk,sid,cid,src,target,score in ready:
                row=ProviderEntityLink.objects.select_for_update().get(pk=pk)
                if cid in owned or row.is_verified or row.decision in ("ambiguous","rejected"):
                    raise CommandError("Conflicting ownership")
                if row.canonical_object_id is not None and (
                    row.canonical_content_type_id!=ct.pk or row.canonical_object_id!=cid):
                    raise CommandError("Preclaimed other club")
                row.canonical_content_type=ct;row.canonical_object_id=cid
                row.is_verified=True;row.decision="accepted"
                row.resolution_method="alias";row.confidence=1.0
                row.evidence={**(row.evidence or {}),
                    "verified_rule":"unique_generic_designator_core_same_verified_tournament_v1",
                    "fuzzy_similarity":score}
                row.save()
                owned.add(cid)
        self.stdout.write("NEW_CLUBS="+str(len(ready))+" HTTP=0 VPS=UNTOUCHED")
