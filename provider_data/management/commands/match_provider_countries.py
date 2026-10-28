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

from django.core.management.base import BaseCommand, CommandError
from football.models import ExternalTournamentId
from provider_data.models import ProviderEntityLink
from provider_data.services.bsd_team_first_identity import _league_country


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
    for external_id,tournament in ExternalTournamentId.objects.filter(
        provider="api_football"
    ).select_related("tournament").values_list(
        "external_id","tournament__country_code"
    ).iterator(chunk_size=1000):
        code = str(tournament or "").strip().upper()
        if len(code) in (2,3) and code.isalpha():
            api[code][0].add(code)
    return {k:(v[0],v[1]) for k,v in bsd.items()}, {k:(v[0],v[1]) for k,v in api.items()}


class Command(BaseCommand):
    help = "Country-only offline BSD ↔ API tournament-backed country catalog"

    def add_arguments(self, parser):
        parser.add_argument("--output",default="",help="Optional JSON report path")

    def handle(self,*args,**opts):
        bsd,api=build_catalog()
        matched,missing_bsd,missing_api=match_country_facts(bsd,api)
        result={"matched":matched, "bsd_only":missing_bsd,
                "api_only":missing_api,
                "bsd_count":len(bsd),"api_count":len(api),
                "note":"API side derives from canonical Tournament.country_code with ExternalTournamentId; not independent API wire proof"}
        self.stdout.write("COUNTRIES BSD=%d API=%d MATCHED=%d BSD_ONLY=%d API_ONLY=%d" % (
            len(bsd),len(api),len(matched),len(missing_bsd),len(missing_api)))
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
