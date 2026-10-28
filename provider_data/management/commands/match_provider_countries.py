"""Stage 1 ONLY: country catalog BSD ↔ API-Football, offline.

BSD country facts come from saved native tournament evidence.
API country facts come from canonical tournaments that have explicit
API-Football native tournament IDs. No club/match/season resolution.
This is a country comparison, not a claim that canonical country fields
were independently observed from the API wire.
"""
import json
from collections import Counter, defaultdict
from pathlib import Path
import re

from django.core.management.base import BaseCommand, CommandError
from football.models import ExternalTournamentId
from provider_data.archive_models import ProviderArchiveReceipt, ProviderArchiveEntityObservation
from provider_data.models import Provider
from provider_data.models import ProviderEntityLink
from provider_data.services.bsd_team_first_identity import _league_country, exact_name, country_code


def valid_api_code(value):
    code = str(value or "").strip().upper()
    return code if re.fullmatch(r"[A-Z]{2,3}(?:-[A-Z]{2,3})?", code) else ""


def match_country_facts(bsd, api):
    """Unique explicit common code, or unique common normalized native name.

    Each side maps label -> (sets of codes, sets of names). No fuzzy aliases.
    Multiple names/codes with competing destinations remain unresolved.
    """
    def index(rows):
        out = defaultdict(set)
        for label, facts in rows.items():
            codes, names = facts
            for key in codes:
                out[("code", key)].add(label)
            for key in names:
                out[("name", key)].add(label)
        return out
    # Explicit ISO alpha-3 / alpha-2 equivalence; never fuzzy-match codes.
    # BSD may store USA as a three-letter code, API-Football uses US.
    iso_equivalent = {"USA": "US"}
    def normalize_codes(rows):
        return {
            label: ({iso_equivalent.get(code, code) for code in codes}, names)
            for label, (codes, names) in rows.items()
        }
    bsd, api = normalize_codes(bsd), normalize_codes(api)
    a, b = index(bsd), index(api)
    proposals = defaultdict(set)
    evidence = defaultdict(set)
    for key, src in a.items():
        dst = b.get(key, set())
        if len(src) == len(dst) == 1:
            one, two = next(iter(src)), next(iter(dst))
            proposals[one].add(two)
            evidence[(one,two)].add(key)
    reverse = defaultdict(set)
    for src, destinations in proposals.items():
        for dst in destinations:
            reverse[dst].add(src)
    matched = []
    for src, destinations in sorted(proposals.items()):
        if len(destinations) != 1:
            continue
        dst = next(iter(destinations))
        if len(reverse[dst]) != 1:
            continue
        # Conflicting explicit code sets veto even a common name.
        ac, _ = bsd[src]
        bc, _ = api[dst]
        if ac and bc and not ac.intersection(bc):
            continue
        matched.append({"bsd":src, "api":dst,
                        "evidence":[list(x) for x in sorted(evidence[(src,dst)])]})
    used_bsd = {m["bsd"] for m in matched}
    used_api = {m["api"] for m in matched}
    return matched, sorted(set(bsd)-used_bsd), sorted(set(api)-used_api)


def build_catalog():
    bsd = defaultdict(lambda:[set(),set()])
    for external_id, name, evidence in ProviderEntityLink.objects.filter(
        provider__slug="bsd_football", entity_type="tournament"
    ).values_list("external_id","external_name","evidence").iterator(chunk_size=1000):
        country = _league_country(type("NativeLeague", (), {"evidence":evidence})())
        codes,names=country
        if codes or names:
            # Group by explicit native country label, or source code.
            raw = evidence if isinstance(evidence,dict) else {}
            label = str(raw.get("country_name") or raw.get("country") or raw.get("country_code") or "").strip()
            if isinstance(raw.get("country"),dict):
                label = str(raw["country"].get("name") or raw["country"].get("code") or "").strip()
            if not label:
                label = sorted(names or codes)[0]
            bsd[label][0].update(codes)
            bsd[label][1].update(names)
    api = defaultdict(lambda:[set(),set()])
    provenance = Counter()
    provider = Provider.objects.filter(slug="api_football").first()
    if provider:
        # A saved /countries receipt contains the API-Football native catalog.
        # Read at most the newest successful receipt, no provider HTTP.
        receipt = ProviderArchiveReceipt.objects.filter(
            provider=provider, endpoint="/countries",
            http_status=200, payload_json_valid=True
        ).order_by("-pk").first()
        if receipt:
            try:
                payload = receipt.json()
            except (ValueError, OSError, EOFError):
                payload = {}
            for item in payload.get("response", []) if isinstance(payload, dict) else []:
                if not isinstance(item, dict):
                    continue
                name = item.get("name")
                code = item.get("code")
                if not isinstance(name, str) or not name.strip():
                    continue
                name = name.strip()
                api[name][1].add(exact_name(name))
                if valid_api_code(code):
                    api[name][0].add(str(code).upper())
                provenance["countries_native_receipt"] += 1
        # /leagues observations contain source-native country objects.
        # Extract country facts only from explicit country fields.
        obs = ProviderArchiveEntityObservation.objects.filter(
            provider=provider, receipt__endpoint="/leagues",
            receipt__http_status=200
        ).values_list("data",flat=True)
        for data in obs.iterator(chunk_size=1000):
            if not isinstance(data, dict):
                continue
            country = data.get("country")
            if not isinstance(country, dict):
                continue
            label = country.get("name")
            if not isinstance(label,str) or not label.strip():
                continue
            label = label.strip()
            api[label][1].add(exact_name(label))
            code = valid_api_code(country.get("code"))
            if code:
                api[label][0].add(code)
            provenance["leagues_native_observation"] += 1
    # Canonical country_code is an explicit FALLBACK, not a native observation.
    # Do not call fallback rows independent provider-country proof.
    if not api:
        for external_id,tournament in ExternalTournamentId.objects.filter(
            provider="api_football"
        ).values_list("external_id","tournament__country_code").iterator(chunk_size=1000):
            code = valid_api_code(tournament)
            if code:
                api[code][0].add(code)
                provenance["canonical_fallback"] += 1
    return ({k:(v[0],v[1]) for k,v in bsd.items()},
            {k:(v[0],v[1]) for k,v in api.items()}, dict(provenance))


class Command(BaseCommand):
    help = "Country-only offline BSD ↔ API tournament-backed country catalog"

    def add_arguments(self, parser):
        parser.add_argument("--output",default="",help="Optional JSON report path")

    def handle(self,*args,**opts):
        bsd,api,provenance=build_catalog()
        matched,missing_bsd,missing_api=match_country_facts(bsd,api)
        regions = {"Africa", "Asia", "Europe", "International", "North America", "Oceania", "South America", "World"}\n        regional_bsd = sorted(set(missing_bsd) & regions)\n        national_bsd = sorted(set(missing_bsd) - regions)\n        result={"matched":matched, "bsd_only":missing_bsd,\n                "bsd_regions":regional_bsd, "bsd_national_unmatched":national_bsd,
                "api_only":missing_api,"provenance":provenance,
                "bsd_count":len(bsd),"api_count":len(api),
                "note":"Native /countries and /leagues observations preferred. Canonical fallback is not independent provider proof."}
        self.stdout.write("COUNTRIES BSD=%d API=%d MATCHED=%d BSD_ONLY=%d API_ONLY=%d" % (
            len(bsd),len(api),len(matched),len(missing_bsd),len(missing_api)))
        self.stdout.write("API_COUNTRY_PROVENANCE="+repr(provenance))\n        self.stdout.write("BSD_REGIONAL_CATEGORIES="+repr(regional_bsd))\n        self.stdout.write("BSD_UNMATCHED_COUNTRIES="+repr(national_bsd))
        if not provenance.get("countries_native_receipt") and not provenance.get("leagues_native_observation"):
            self.stdout.write("API_COUNTRY_NATIVE_ARCHIVE=MISSING — existing canonical country codes are fallback only")
        for row in matched:
            self.stdout.write("COUNTRY_MATCH BSD=%s API=%s evidence=%s" % (
                row["bsd"],row["api"],row["evidence"]))
        if opts["output"]:
            out=Path(opts["output"]).expanduser().resolve()
            if out.suffix.lower() != ".json":
                raise CommandError("Output must be a JSON file")
            out.parent.mkdir(parents=True,exist_ok=True)
            out.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
            self.stdout.write("REPORT="+str(out))
        self.stdout.write("HTTP=0 DB_WRITES=0 VPS=UNTOUCHED")
