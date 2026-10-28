"""Match BSD tournaments to API-Football using native country and league names.

This stage never infers countries from teams or matches. The 57 verified
tournament identities remain untouched; new claims require reciprocal
uniqueness inside the same country, canonical API ID and no conflict.
"""
from collections import Counter, defaultdict

from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from football.models import ExternalTournamentId, Tournament
from provider_data.archive_models import ProviderArchiveEntityObservation
from provider_data.models import Provider, ProviderEntityLink
from provider_data.management.commands.match_provider_countries import (
    build_catalog, match_country_facts,
)
from provider_data.services.bsd_team_first_identity import exact_name

REGIONS = {"Africa", "Asia", "Europe", "International", "North America",
           "Oceania", "South America", "World"}


def league_name(data):
    league = data.get("league") if isinstance(data, dict) else None
    return league.get("name", "") if isinstance(league, dict) else ""


def league_id(data):
    league = data.get("league") if isinstance(data, dict) else None
    return str(league.get("id", "")) if isinstance(league, dict) else ""


def candidates_from_catalog(bsd_rows, api_rows, established, country_pairs):
    """Return only unique reciprocal (country, league name) matches."""
    bsd_by_key, api_by_key = defaultdict(set), defaultdict(set)
    for row in bsd_rows:
        country = row["country"]
        name = exact_name(row["name"])
        if name and country in country_pairs:
            bsd_by_key[(country_pairs[country], name)].add(row["id"])
    for row in api_rows:
        name = exact_name(row["name"])
        if name:
            api_by_key[(row["country"], name)].add(row["canonical"])
    proposed, stats = [], Counter()
    reverse = defaultdict(set)
    for key, sources in bsd_by_key.items():
        targets = api_by_key.get(key, set())
        if len(sources) != 1 or len(targets) != 1:
            stats["ambiguous_or_missing"] += 1
            continue
        sid, tid = next(iter(sources)), next(iter(targets))
        if sid in established:
            if established[sid] == tid:
                stats["already_verified"] += 1
            else:
                stats["verified_conflict"] += 1
            continue
        proposed.append((sid, tid, key))
        reverse[tid].add(sid)
    ready = [(s,t,key) for s,t,key in proposed if len(reverse[t]) == 1
             and t not in set(established.values())]
    stats["reverse_conflicts"] += len(proposed)-len(ready)
    return ready, stats


def build_candidates():
    bsd = Provider.objects.get(slug="bsd_football")
    api = Provider.objects.get(slug="api_football")
    ct = ContentType.objects.get_for_model(Tournament)
    bsd_countries, api_countries, _ = build_catalog()
    matched, _, _ = match_country_facts(bsd_countries, api_countries)
    pairs = {row["bsd"]: row["api"] for row in matched}
    # International regions are competition scopes, NOT countries.
    # Match only the individual league's exact, unique native name;
    # never create a region-to-World country identity.
    for region in REGIONS:
        if region != "World":
            pairs[region] = "World"
    sources = []
    for row in ProviderEntityLink.objects.filter(provider=bsd,entity_type="tournament").iterator(chunk_size=200):
        ev = row.evidence if isinstance(row.evidence, dict) else {}
        c = ev.get("country_name") or ev.get("country") or ev.get("country_code")
        if isinstance(c,dict):
            c = c.get("name") or c.get("code")
        if isinstance(c,str):
            if row.decision in ("rejected", "ambiguous"):
                continue
            sources.append({"id":row.external_id,"name":row.external_name,
                            "country":c.strip(),"pk":row.pk})
    native_leagues = defaultdict(set)
    for data in ProviderArchiveEntityObservation.objects.filter(
        provider=api,receipt__endpoint="/leagues",
        receipt__http_status=200,
    ).values_list("data",flat=True).iterator(chunk_size=1000):
        if not isinstance(data,dict):
            continue
        country = data.get("country")
        label = country.get("name") if isinstance(country,dict) else None
        lid, name = league_id(data), league_name(data)
        if lid and name and isinstance(label,str):
            native_leagues[lid].add((label, name))
    ids = {str(native):canonical for native,canonical in
           ExternalTournamentId.objects.filter(provider="api_football").values_list(
               "external_id","tournament_id").iterator(chunk_size=1000)}
    targets = []
    for native,facts in native_leagues.items():
        if len(facts) != 1 or native not in ids:
            continue
        country,name = next(iter(facts))
        targets.append({"country":country,"name":name,
                        "canonical":ids[native],"native":native})
    established = {sid:tid for sid,tid in ProviderEntityLink.objects.filter(
        provider=bsd,entity_type="tournament",is_verified=True,decision="accepted",
        canonical_content_type=ct).values_list("external_id","canonical_object_id")}
    ready, stats = candidates_from_catalog(sources,targets,established,pairs)
    lookup = {r["id"]:r for r in sources}
    out = []
    for sid, tid, key in ready:
        row = ProviderEntityLink.objects.get(pk=lookup[sid]["pk"])
        if row.canonical_object_id is not None and (
            row.canonical_object_id != tid or row.canonical_content_type_id != ct.pk
        ):
            stats["preclaim_conflicts"] += 1
            continue
        out.append((row.pk, sid, tid, key))
    stats["bsd_tournaments"] = len(sources)
    stats["api_native_leagues"] = len(targets)
    stats["country_pairs"] = len(pairs)
    stats["established"] = len(established)
    stats["ready"] = len(out)
    return sorted(out), stats


class Command(BaseCommand):
    help = "All-country BSD tournament names vs source-native API leagues"

    def add_arguments(self, parser):
        parser.add_argument("--apply",action="store_true")
        parser.add_argument("--expected-ids",default="")

    def handle(self,*args,**options):
        candidates,counts=build_candidates()
        ids=",".join(str(pk) for pk,_,_,_ in candidates) or "NONE"
        self.stdout.write("TOURNAMENT_COUNTRY_MATCH "+repr(dict(counts)))
        self.stdout.write("READY_IDS="+ids)
        for pk,s,t,(country,name) in candidates:
            self.stdout.write("READY_TOURNAMENT BSD=%s CANONICAL=%s COUNTRY=%s NAME=%s" %
                              (s,t,country,name))
        if not options["apply"]:
            self.stdout.write("MODE=PREVIEW HTTP=0 DB_WRITES=0 VPS=UNTOUCHED")
            return
        if options["expected_ids"] != ids or ids == "NONE":
            raise CommandError("No confirmed matching preview set; refusing apply")
        bsd=Provider.objects.get(slug="bsd_football")
        ct=ContentType.objects.get_for_model(Tournament)
        with transaction.atomic():
            Provider.objects.select_for_update().get(pk=bsd.pk)
            fresh,_=build_candidates()
            if fresh!=candidates:
                raise CommandError("Country or native league evidence changed")
            for pk,s,t,key in fresh:
                row=ProviderEntityLink.objects.select_for_update().get(pk=pk)
                if row.is_verified or row.decision in ("rejected","ambiguous"):
                    raise CommandError("Existing claim changed")
                if row.canonical_object_id is not None and (
                    row.canonical_object_id != t or row.canonical_content_type_id != ct.pk
                ):
                    raise CommandError("Existing canonical target conflicts")
                if ProviderEntityLink.objects.filter(provider=bsd,entity_type="tournament",
                    canonical_content_type=ct,canonical_object_id=t,
                    is_verified=True,decision="accepted").exclude(pk=pk).exists():
                    raise CommandError("Reverse verified collision")
                row.canonical_content_type=ct
                row.canonical_object_id=t
                row.decision="accepted"
                row.resolution_method="exact"
                row.confidence=1.0
                row.is_verified=True
                api_id = ExternalTournamentId.objects.filter(
                    provider="api_football", tournament_id=t
                ).values_list("external_id", flat=True).first()
                if not api_id:
                    raise CommandError("API-Football native tournament ID missing")
                row.evidence={**(row.evidence if isinstance(row.evidence,dict) else {}),
                              "verified_rule":"native_country_unique_tournament_name_v1",
                              "country":key[0],"normalized_name":key[1],
                              "api_football_tournament_id":str(api_id)}
                row.save()
        self.stdout.write("NEW_VERIFIED_TOURNAMENTS=%d HTTP=0 VPS=UNTOUCHED" % len(candidates))
