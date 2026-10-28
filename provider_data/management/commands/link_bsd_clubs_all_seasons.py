"""Offline club linking from tournament participation, including unmatched seasons.

Use all archived BSD match league/team memberships; API membership is observed
canonical Match tournament+team. No dependency on mapped season and no inferred
match identity. Exact native names only, reciprocal uniqueness and safe conflicts.
"""
from collections import Counter, defaultdict
import re
import unicodedata
from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from football.models import Match, Team, Tournament, ExternalTeamId
from provider_data.models import Provider, ProviderEntityLink, ProviderMatchLink
from provider_data.services.bsd_team_first_identity import (
    exact_name, category_conflict, _league_country, _country_facts,
    _country_comparison, _official_api_teams
)


# Alias matching is conservative: preserve identity-bearing age, gender,
# reserve and city tokens. Historical names are never automatically guessed.
CYRILLIC = dict(zip(
    "абвгдежзийклмнопрстуфхцчшщыьэюя",
    ("a","b","v","g","d","e","zh","z","i","y","k","l","m","n",
     "o","p","r","s","t","u","f","kh","ts","ch","sh","shch",
     "y","","e","yu","ya")
))
OPTIONAL_PREFIX = re.compile(r"^(?:fc|fk|cf|sc|ac|afc|f c|фк)\s+",re.I)
OPTIONAL_SUFFIX = re.compile(r"\s+(?:fc|fk|cf|sc|ac|afc|фк)$",re.I)


def alias_key(value):
    if not isinstance(value,str):
        return ""
    text=unicodedata.normalize("NFKD",value).casefold()
    text="".join(c for c in text if not unicodedata.combining(c))
    text=OPTIONAL_PREFIX.sub("",text)
    text=OPTIONAL_SUFFIX.sub("",text)
    text="".join(CYRILLIC.get(c,c) for c in text)
    return "".join(c for c in text if c.isalnum())


CLUB_WORDS = re.compile(r"\\b(?:football club|futbol club|futebol clube|soccer club|sporting club|club de futbol|club de football)\\b", re.I)
WORD_INITIALS = re.compile(r"^(?:fc|fk|cf|sc|afc|ac|фк)[.\\s-]+|[.\\s-]+(?:fc|fk|cf|sc|afc|ac|фк)$", re.I)


def extended_alias_key(value):
    """Remove ONLY complete generic club designators, keep place and B/U21/W."""
    if not isinstance(value, str):
        return ""
    value = unicodedata.normalize("NFKD", value).casefold()
    value = "".join(c for c in value if not unicodedata.combining(c))
    value = CLUB_WORDS.sub(" ", value)
    value = WORD_INITIALS.sub("", value)
    value = re.sub(r"\\b(?:football|futbol|futebol|soccer|club|clube|klub)\\b", " ", value)
    return alias_key(value)


def memberships(rows, leagues):
    result=defaultdict(set)
    for ev in rows:
        if not isinstance(ev,dict):continue
        league=str(ev.get("league_id") or "")
        if league not in leagues:continue
        for key in ("home_team_id","away_team_id"):
            val=ev.get(key)
            if val is not None and str(val).strip():
                result[str(val)].add(leagues[league])
    return result


def reciprocal_unique(candidates):
    proposed={sid:next(iter(ids)) for sid,ids in candidates.items() if len(ids)==1}
    reverse=Counter(proposed.values())
    return {sid:tid for sid,tid in proposed.items() if reverse[tid]==1}


def plan():
    bsd=Provider.objects.get(slug="bsd_football")
    tct=ContentType.objects.get_for_model(Tournament)
    team_ct=ContentType.objects.get_for_model(Team)
    leagues=dict(ProviderEntityLink.objects.filter(
        provider=bsd,entity_type="tournament",is_verified=True,
        decision="accepted",canonical_content_type=tct
    ).values_list("external_id","canonical_object_id"))
    league_rows={r.canonical_object_id:r for r in ProviderEntityLink.objects.filter(
        provider=bsd,entity_type="tournament",is_verified=True,
        decision="accepted",canonical_content_type=tct
    ).iterator(chunk_size=300)}
    # Include EVERY BSD season: source membership comes from fixtures'
    # native league_id, never from a resolved API season or a matched year.
    evidence=ProviderEntityLink.objects.filter(
        provider=bsd,entity_type="match"
    ).values_list("evidence",flat=True)
    source=memberships(evidence.iterator(chunk_size=3000),leagues)

    # Canonical participation across all seasons of the same league.
    target=defaultdict(set)
    matches=Match.objects.filter(tournament_id__in=set(leagues.values())
        ).values_list("tournament_id","home_team_id","away_team_id")
    for tid,home,away in matches.iterator(chunk_size=3000):
        if home:target[home].add(tid)
        if away:target[away].add(tid)
    api_items=list(ExternalTeamId.objects.filter(
        provider="api_football").select_related("team").iterator(chunk_size=2000))
    api_native=_official_api_teams({str(i.external_id) for i in api_items})
    by_name=defaultdict(set)
    by_alias=defaultdict(set)
    by_extended=defaultdict(set)
    team_targets={}
    for item in api_items:
        team_targets[item.team_id]=item.team
        names={item.team.name,item.team.short_name}
        native=api_native.get(str(item.external_id),{})
        if native.get("name"):names.add(native["name"])
        for name in names:
            key=exact_name(name)
            if len(key)>=4:by_name[key].add(item.team_id)
            alias=alias_key(name)
            if len(alias)>=5:by_alias[alias].add(item.team_id)
            extended=extended_alias_key(name)
            if len(extended)>=6:by_extended[extended].add(item.team_id)

    rows=list(ProviderEntityLink.objects.filter(
        provider=bsd,entity_type="team").order_by("pk"))
    fixed={r.external_id:r.canonical_object_id for r in rows
        if r.is_verified and r.decision=="accepted" and
        r.canonical_content_type_id==team_ct.pk}
    claims=defaultdict(set)
    diagnostics=Counter()
    for row in rows:
        if row.external_id in fixed:
            diagnostics["already_verified"]+=1
            continue
        if row.is_verified or row.decision in ("rejected","ambiguous"):
            diagnostics["blocked"]+=1
            continue
        source_leagues=source.get(row.external_id,set())
        if not source_leagues:
            diagnostics["no_bsd_participation"]+=1
            continue
        matches_by_name=by_name.get(exact_name(row.external_name),set())
        if not matches_by_name:
            matches_by_name=by_alias.get(alias_key(row.external_name),set())
            if matches_by_name:
                diagnostics["alias_candidates"]+=1
        if not matches_by_name:
            matches_by_name=by_extended.get(extended_alias_key(row.external_name),set())
            if matches_by_name:
                diagnostics["extended_alias_candidates"]+=1
        if not matches_by_name:
            diagnostics["no_native_name"]+=1
            continue
        for cid in matches_by_name:
            if not source_leagues.intersection(target.get(cid,set())):
                continue
            club=team_targets[cid]
            if row.canonical_object_id is not None and (
                row.canonical_content_type_id!=team_ct.pk or
                row.canonical_object_id!=cid
            ):continue
            # Women's/youth/reserve are NOT interchangeable with senior sides.
            valid=True
            for league_id in source_leagues.intersection(target[cid]):
                league=league_rows.get(league_id)
                if league and category_conflict(row.external_name,league.external_name,club):
                    valid=False
                    break
                if league:
                    agreement, contradiction=_country_comparison(
                        _league_country(league),_country_facts(club.country_code))
                    if contradiction:
                        valid=False
                        break
            if valid:claims[row.external_id].add(cid)
        if not claims[row.external_id]:
            diagnostics["no_compatible_participant"]+=1
    proposed=reciprocal_unique(claims)
    for sid,cid in list(proposed.items()):
        if cid in set(fixed.values()):
            del proposed[sid]
            diagnostics["already_owned"]+=1
    diagnostics["ready"]=len(proposed)
    diagnostics["total"]=len(rows)
    return sorted((sid,cid) for sid,cid in proposed.items()),dict(diagnostics)


class Command(BaseCommand):
    help="BSD ↔ API club mapping by tournament membership, ALL seasons included"

    def add_arguments(self,parser):
        parser.add_argument("--apply",action="store_true")
        parser.add_argument("--expected-count",type=int)

    def handle(self,*args,**opts):
        proposed,stats=plan()
        self.stdout.write("BSD_CLUBS "+repr(stats))
        self.stdout.write("READY_COUNT="+str(len(proposed)))
        if not opts["apply"]:
            self.stdout.write("MODE=PREVIEW HTTP=0 DB_WRITES=0 VPS=UNTOUCHED")
            return
        if not proposed or opts["expected_count"]!=len(proposed):
            raise CommandError("Exact candidate count from preview required")
        bsd=Provider.objects.get(slug="bsd_football")
        ct=ContentType.objects.get_for_model(Team)
        with transaction.atomic():
            Provider.objects.select_for_update().get(pk=bsd.pk)
            fresh,_=plan()
            if fresh!=proposed:raise CommandError("Candidate set changed")
            owned=set(ProviderEntityLink.objects.filter(
                provider=bsd,entity_type="team",is_verified=True,
                decision="accepted",canonical_content_type=ct
            ).values_list("canonical_object_id",flat=True))
            if len(set(cid for _,cid in fresh))!=len(fresh):
                raise CommandError("Nonunique targets")
            for sid,cid in fresh:
                row=ProviderEntityLink.objects.select_for_update().get(
                    provider=bsd,entity_type="team",external_id=sid)
                if cid in owned or row.is_verified or row.decision in ("rejected","ambiguous"):
                    raise CommandError("Concurrent claim")
                if row.canonical_object_id is not None and (
                    row.canonical_content_type_id!=ct.pk or row.canonical_object_id!=cid
                ):raise CommandError("Preclaim conflict")
                row.canonical_content_type=ct
                row.canonical_object_id=cid
                row.decision="accepted"
                row.is_verified=True
                row.resolution_method="provider_id"
                row.confidence=1.0
                row.evidence={**(row.evidence or {}),
                    "verified_rule":"reciprocal_native_name_tournament_membership_all_seasons_v1"}
                row.save()
                owned.add(cid)
        self.stdout.write("NEW_CLUBS="+str(len(proposed))+" HTTP=0 VPS=UNTOUCHED")
