"""Identify each remaining BSD tournament and its precise matching blocker.

Read only local provider archive and canonical links; no provider requests.
"""
from collections import defaultdict

from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand

from football.models import ExternalTournamentId, Tournament
from provider_data.archive_models import ProviderArchiveEntityObservation
from provider_data.management.commands.match_provider_countries import (
    build_catalog, match_country_facts,
)
from provider_data.management.commands.match_provider_tournaments import (
    REGIONS, build_candidates, league_id, league_name,
)
from provider_data.models import Provider, ProviderEntityLink
from provider_data.services.bsd_team_first_identity import exact_name


def diagnose(source, country_pairs, api_entries, already_targets):
    country = source["country"]
    expected = country_pairs.get(country)
    if country in REGIONS and country != "World":
        expected = "World"
    name = exact_name(source["name"])
    same_country = [t for t in api_entries if t["country"] == expected]
    exact = [t for t in same_country if exact_name(t["name"]) == name]
    elsewhere = [t for t in api_entries if exact_name(t["name"]) == name]
    if source["decision"] in ("rejected", "ambiguous"):
        return "blocked_decision", exact
    if not country or expected is None:
        return "missing_or_unknown_country", exact
    if not name:
        return "missing_bsd_name", exact
    if source["claimed"] and not source["verified"] and exact:
        if source["claimed_target"] not in {t["canonical"] for t in exact}:
            return "preclaim_target_conflict", exact
    if len({t["canonical"] for t in exact}) > 1:
        return "multiple_api_targets", exact
    if exact and exact[0]["canonical"] in already_targets:
        return "api_target_already_claimed", exact
    if len(exact) == 1:
        return "exact_match_not_promoted", exact
    if elsewhere:
        return "same_name_different_country", elsewhere
    if source["claimed"] and not source["verified"]:
        return "preclaim_not_confirmed_by_native_name", same_country
    if not same_country:
        return "no_api_native_tournaments_in_scope", []
    return "different_name_or_missing_api_tournament", same_country


class Command(BaseCommand):
    help = "Show exact reasons for unsolved BSD tournament identities."

    def handle(self, *args, **opts):
        bsd = Provider.objects.get(slug="bsd_football")
        api = Provider.objects.get(slug="api_football")
        ct = ContentType.objects.get_for_model(Tournament)
        bsd_c, api_c, _ = build_catalog()
        confirmed, _, _ = match_country_facts(bsd_c, api_c)
        countries = {m["bsd"]: m["api"] for m in confirmed}
        candidates, _ = build_candidates()
        candidate_pks = {pk for pk, _, _, _ in candidates}
        verified = set(ProviderEntityLink.objects.filter(
            provider=bsd, entity_type="tournament", is_verified=True,
            decision="accepted", canonical_content_type=ct,
            canonical_object_id__isnull=False,
        ).values_list("pk", flat=True))
        already_targets = set(ProviderEntityLink.objects.filter(
            provider=bsd, entity_type="tournament", is_verified=True,
            decision="accepted", canonical_content_type=ct,
        ).values_list("canonical_object_id", flat=True))
        ids = dict(ExternalTournamentId.objects.filter(
            provider="api_football").values_list("external_id", "tournament_id"))
        native = defaultdict(set)
        for data in ProviderArchiveEntityObservation.objects.filter(
            provider=api, receipt__endpoint="/leagues", receipt__http_status=200
        ).values_list("data",flat=True).iterator(chunk_size=1000):
            if not isinstance(data, dict):
                continue
            lid, name = league_id(data), league_name(data)
            c = data.get("country")
            country = c.get("name") if isinstance(c, dict) else None
            if lid and name and isinstance(country, str):
                native[lid].add((country,name))
        api_entries = []
        for lid, facts in native.items():
            if lid in ids and len(facts) == 1:
                country,name = next(iter(facts))
                api_entries.append({"native":lid,"canonical":ids[lid],
                                    "country":country,"name":name})
        remaining = []
        for row in ProviderEntityLink.objects.filter(
            provider=bsd, entity_type="tournament"
        ).order_by("external_id"):
            if row.pk in verified or row.pk in candidate_pks:
                continue
            e = row.evidence if isinstance(row.evidence,dict) else {}
            c = e.get("country_name") or e.get("country") or e.get("country_code")
            if isinstance(c, dict):
                c = c.get("name") or c.get("code")
            source = {"country":c.strip() if isinstance(c,str) else "",
                      "name":row.external_name, "decision":row.decision,
                      "claimed":row.canonical_object_id is not None,
                      "claimed_target":row.canonical_object_id,
                      "verified":row.is_verified}
            reason, possible = diagnose(source,countries,api_entries,already_targets)
            remaining.append((row.external_id,source["country"],row.external_name,
                              reason,possible))
        self.stdout.write("REMAINING_BSD_TOURNAMENTS="+str(len(remaining)))
        for sid,country,name,reason,possible in remaining:
            self.stdout.write("UNRESOLVED BSD=%s COUNTRY=%s NAME=%s REASON=%s" %
                              (sid,country,name,reason))
            if reason in ("same_name_different_country", "multiple_api_targets",
                          "api_target_already_claimed", "exact_match_not_promoted"):
                for match in possible[:6]:
                    self.stdout.write("  API_ID=%s CANONICAL=%s COUNTRY=%s NAME=%s" %
                                      (match["native"],match["canonical"],
                                       match["country"],match["name"]))
        self.stdout.write("HTTP=0 DB_WRITES=0 VPS=UNTOUCHED")
