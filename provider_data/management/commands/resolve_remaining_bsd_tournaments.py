"""Finish BSD tournament identity from native names + existing pinned canonical IDs.

Only use API-Football native /leagues observations and ExternalTournamentId.
A preclaim is an anchor, never proof by itself. Requires unique explicit
competition-name alias and compatible source region/country.
"""
from collections import Counter, defaultdict
from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from football.models import ExternalTournamentId, Tournament
from provider_data.archive_models import ProviderArchiveEntityObservation
from provider_data.models import Provider, ProviderEntityLink, ProviderMatchLink
from provider_data.management.commands.match_provider_countries import build_catalog, match_country_facts
from provider_data.management.commands.match_provider_tournaments import REGIONS, league_id, league_name
from provider_data.services.bsd_team_first_identity import exact_name

# Competition-specific explicit synonyms; year/sponsor removal is never global.
ALIASES = {
    "ligamxclausura": {"ligamxclausura", "ligamx"},
    "stoiximansuperleague": {"stoiximansuperleague", "superleague1", "superleague"},
    "africacupofnations2023": {"africacupofnations", "afcon", "africacupofnations2023"},
    "internationalfriendlygames": {"friendlies", "internationalfriendlies", "friendlyinternational"},
    "ligaf": {"ligaf", "primeradivisionwomen", "primeradivisionfemenina", "femeninaprimera", "womensprimera", "ligaiberdrola"},
    "coupedetunisie": {"coupedetunisie", "tunisiancup", "coupetunisie"},
    "chinesesuperleague": {"chinesesuperleague", "superleague"},
    "worldcupqualificationuefa": {"worldcupqualificationeurope", "worldcupqualificationuefa"},
    "worldcupqualificationconmebol": {"worldcupqualificationsouthamerica", "worldcupqualificationconmebol"},
    "worldcupqualificationcaf": {"worldcupqualificationafrica", "worldcupqualificationcaf"},
    "worldcupqualificationafc": {"worldcupqualificationasia", "worldcupqualificationafc"},
    "worldcupqualificationofc": {"worldcupqualificationoceania", "worldcupqualificationofc"},
    "uefaeuro2024": {"eurochampionship", "eurochampionship2024", "uefaeuro", "uefaeuro2024"},
    "copaamerica2024": {"copaamerica", "copaamerica2024"},
    "afcasiancup2023": {"asiancup", "afcasiancup", "afcasiancup2023"},
    "concacafgoldcup2025": {"concacafgoldcup", "goldcup", "concacafgoldcup2025"},
    "nwsl": {"nwsl", "nationalwomenssoccerleague", "womenssoccerleague"},
    "clubfriendlies": {"clubfriendlies", "friendliesclubs", "clubfriendly"},
    "czechfirstleague": {"czechfirstleague", "1liga", "firstleague"},
}


def name_proof(bsd_name, api_name):
    source, target = exact_name(bsd_name), exact_name(api_name)
    return bool(source and target and (
        source == target or target in ALIASES.get(source, set())
    ))


def country_scope(country, api_country, country_pairs):
    expected = "World" if country in REGIONS and country != "World" else country_pairs.get(country)
    return bool(expected and api_country == expected)


def fixture_proofs(provider):
    """Two already independently verified fixtures with distinct club pairs."""
    found=defaultdict(lambda: defaultdict(set))
    rows=ProviderMatchLink.objects.filter(
        provider=provider,is_verified=True,is_safe=True
    ).exclude(external_tournament_id="").values_list(
        "external_tournament_id","match__tournament_id",
        "match_id","match__home_team_id","match__away_team_id"
    )
    for league,tid,mid,home,away in rows.iterator(chunk_size=1000):
        found[str(league)][tid].add((mid,home,away))
    result={}
    for league, choices in found.items():
        if len(choices)!=1:
            continue
        tid, proofs=next(iter(choices.items()))
        if len({p[0] for p in proofs})>=2 and len({(p[1],p[2]) for p in proofs})>=2:
            result[league]=tid
    return result


def choose_verified_target(source_id, claimed_target, options, fixture_targets):
    """Prefer existing independently verified fixtures, never an unchecked claim."""
    by_id={x[1]:x for x in options}
    fixture_target=fixture_targets.get(str(source_id))
    if fixture_target is not None:
        if fixture_target in by_id and (claimed_target is None or claimed_target==fixture_target):
            return by_id[fixture_target], "independent_verified_fixtures"
        return None, "fixture_name_or_claim_conflict"
    if len(by_id)==1:
        candidate=next(iter(by_id.values()))
        if claimed_target is None or claimed_target==candidate[1]:
            return candidate, "unique_native_country_name"
    return None, "no_unique_name_match"


def prepare():
    bsd=Provider.objects.get(slug="bsd_football")
    api=Provider.objects.get(slug="api_football")
    ct=ContentType.objects.get_for_model(Tournament)
    bc,ac,_=build_catalog()
    matched,_,_=match_country_facts(bc,ac)
    pairs={x["bsd"]:x["api"] for x in matched}
    native=defaultdict(set)
    for data in ProviderArchiveEntityObservation.objects.filter(
        provider=api,receipt__endpoint="/leagues",receipt__http_status=200
    ).values_list("data",flat=True).iterator(chunk_size=1000):
        if not isinstance(data,dict):continue
        lid,n=league_id(data),league_name(data)
        c=data.get("country")
        country=c.get("name") if isinstance(c,dict) else None
        if lid and n and isinstance(country,str):
            native[lid].add((country,n))
    api_ids=dict(ExternalTournamentId.objects.filter(provider="api_football")
                 .values_list("external_id","tournament_id"))
    all_targets=[]
    for nid,facts in native.items():
        if nid not in api_ids or len(facts)!=1:continue
        country,name=next(iter(facts))
        all_targets.append((nid,api_ids[nid],country,name))
    # Canonical names can supply an additional explicit native alias, but
    # NEVER replace native API identity or manufacture an identity claim.
    canonical_names=dict(Tournament.objects.filter(
        pk__in=[x[1] for x in all_targets]
    ).values_list("pk","name"))
    claims=list(ProviderEntityLink.objects.filter(provider=bsd,entity_type="tournament"))
    owned={r.canonical_object_id for r in claims if r.is_verified and r.decision=="accepted"
           and r.canonical_content_type_id==ct.pk}
    planned=[]
    reasons=Counter()
    fixture_targets=fixture_proofs(bsd)
    for row in claims:
        if row.is_verified and row.decision=="accepted" and row.canonical_content_type_id==ct.pk:
            continue
        if row.decision in ("rejected","ambiguous"):
            reasons["manual_block"]+=1
            continue
        ev=row.evidence if isinstance(row.evidence,dict) else {}
        c=ev.get("country_name") or ev.get("country") or ev.get("country_code")
        if isinstance(c,dict):c=c.get("name") or c.get("code")
        if not isinstance(c,str):
            reasons["missing_country"]+=1
            continue
        scoped=[(nid,tid,country,name) for nid,tid,country,name in all_targets
                if country_scope(c.strip(),country,pairs)]
        named=[x for x in scoped if (
            name_proof(row.external_name,x[3]) or
            (row.canonical_object_id == x[1] and
             name_proof(row.external_name,canonical_names.get(x[1],"")))
        )]
        independent=fixture_targets.get(str(row.external_id))
        # Independently verified fixtures may override naming differences,
        # but only with the same canonical API tournament in the right region.
        options=scoped if independent is not None else named
        selected, method=choose_verified_target(
            row.external_id, row.canonical_object_id, options, fixture_targets
        )
        if selected is None:
            reasons[method]+=1
            reasons["bsd_" + str(row.external_id)] = method
            continue
        nid,tid,country,name=selected
        if row.canonical_object_id is not None and (
            row.canonical_object_id!=tid or row.canonical_content_type_id!=ct.pk
        ):
            reasons["different_preclaim"]+=1
            continue
        if tid in owned:
            reasons["already_claimed"]+=1
            reasons["bsd_" + str(row.external_id)] = "already_claimed"
            continue
        planned.append((row.pk,row.external_id,tid,nid,country,name))
        reasons[method]+=1
    dest=Counter(x[2] for x in planned)
    ready=[x for x in planned if dest[x[2]]==1]
    reasons["collisions"]+=len(planned)-len(ready)
    reasons["ready"]=len(ready)
    reasons["already_verified"]=len(owned)
    return sorted(ready), dict(reasons)


class Command(BaseCommand):
    help="Resolve remaining BSD tournaments with source-native explicit synonyms."
    def add_arguments(self,parser):
        parser.add_argument("--apply",action="store_true")
        parser.add_argument("--expected-ids",default="")
    def handle(self,*args,**opts):
        ready,counts=prepare()
        ids=",".join(str(x[0]) for x in ready) or "NONE"
        self.stdout.write("TOURNAMENT_RESOLVE "+repr(counts))
        self.stdout.write("READY_IDS="+ids)
        for pk,sid,tid,nid,country,name in ready:
            self.stdout.write("READY BSD=%s API=%s CANONICAL=%s COUNTRY=%s API_NAME=%s" %
                              (sid,nid,tid,country,name))
        if not opts["apply"]:
            self.stdout.write("MODE=PREVIEW HTTP=0 DB_WRITES=0 VPS=UNTOUCHED")
            return
        if opts["expected_ids"]!=ids or ids=="NONE":
            raise CommandError("Expected preview IDs required; no writes")
        bsd=Provider.objects.get(slug="bsd_football")
        ct=ContentType.objects.get_for_model(Tournament)
        with transaction.atomic():
            Provider.objects.select_for_update().get(pk=bsd.pk)
            if prepare()[0]!=ready:
                raise CommandError("Stale proposals")
            for pk,sid,tid,nid,country,name in ready:
                row=ProviderEntityLink.objects.select_for_update().get(pk=pk)
                if row.is_verified or row.decision in ("rejected","ambiguous"):
                    raise CommandError("Concurrent claim")
                if row.canonical_object_id is not None and (
                    row.canonical_object_id!=tid or row.canonical_content_type_id!=ct.pk):
                    raise CommandError("Conflicting claim")
                if ProviderEntityLink.objects.filter(provider=bsd,entity_type="tournament",
                    is_verified=True,decision="accepted",canonical_content_type=ct,
                    canonical_object_id=tid).exclude(pk=pk).exists():
                    raise CommandError("Reverse collision")
                if not ExternalTournamentId.objects.filter(provider="api_football",
                    external_id=nid,tournament_id=tid).exists():
                    raise CommandError("API ID changed")
                row.canonical_content_type=ct
                row.canonical_object_id=tid
                row.is_verified=True
                row.decision="accepted"
                row.resolution_method="exact"
                row.confidence=1.0
                row.evidence={**(row.evidence if isinstance(row.evidence,dict) else {}),
                              "verified_rule":"explicit_competition_name_country_v1",
                              "api_football_tournament_id":nid,
                              "api_football_native_name":name,
                              "api_football_native_country":country}
                row.save()
        self.stdout.write("VERIFIED_NEW=%d HTTP=0 VPS=UNTOUCHED" % len(ready))
