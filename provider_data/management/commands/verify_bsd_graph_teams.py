"""Cross-provider BSD team linking: graph discovery + INDEPENDENT catalog proof.

Graph score/time matches cannot verify identities. A new verified team link
requires both held-out fixture consistency AND existing source-native
team-first proof (exact unique names plus independently matching country or
verified tournament), with existing write-time revalidation. HTTP=0.
"""
from collections import Counter
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Q

from football.models import Match, ExternalTeamId, Team, Tournament
from provider_data.archive_models import ProviderArchiveEntityObservation
from provider_data.models import Provider, ProviderEntityLink, ProviderMatchLink
from provider_data.services.bsd_team_first_identity import (
    team_first_candidates, apply_team_first, _official_api_teams,
    _league_country, _country_facts, _country_comparison, category_conflict,
)
from provider_data.management.commands.bsd_fixture_graph_shadow import (
    graph_proposals, heldout_validation, native,
)
from provider_data.management.commands.resolve_bsd_global_identity import parse_dt


FINAL = {"finished", "ft", "afterpenalties", "afterextratime"}


def parse_event(row):
    ev = row["evidence"] if isinstance(row["evidence"], dict) else {}
    status = str(ev.get("status") or "").strip().lower()
    home, away = native(ev.get("home_team_id")), native(ev.get("away_team_id"))
    kickoff = parse_dt(ev.get("kickoff"))
    hs, aws = ev.get("home_score"), ev.get("away_score")
    if (status not in FINAL or not kickoff or not home or not away or home == away
            or type(hs) not in (int, str) or type(aws) not in (int, str)
            or not str(hs).isdigit() or not str(aws).isdigit()):
        return None
    return {"id": native(row["external_id"]), "home": home, "away": away,
            "kickoff": kickoff, "score": (int(hs), int(aws)), "status": "finished"}


def canonical_matches(events):
    if not events:
        return []
    lo = min(e["kickoff"] for e in events) - timedelta(minutes=2)
    hi = max(e["kickoff"] for e in events) + timedelta(minutes=2)
    rows = Match.objects.filter(
        status="finished", start_timestamp__gte=lo, start_timestamp__lte=hi,
    ).values("id", "home_team_id", "away_team_id", "home_score",
             "away_score", "start_timestamp")
    return [
        {"id": str(m["id"]), "home": str(m["home_team_id"]),
         "away": str(m["away_team_id"]), "kickoff": m["start_timestamp"],
         "score": (m["home_score"], m["away_score"])}
        for m in rows if m["home_score"] is not None and m["away_score"] is not None
    ]


def independent_catalog_matches(candidate_ids, *, page_size=2000):
    """All catalog pages, not just those that happen to overlap graph page."""
    eligible = {}
    cursor = 0
    while True:
        counts, candidates = team_first_candidates(
            after_id=cursor, limit=page_size,
        )
        for item in candidates:
            if str(item["bsd_team_id"]) in candidate_ids:
                eligible[str(item["bsd_team_id"])] = item
        next_id = counts.get("next_after_id", cursor)
        if counts.get("scanned", 0) < page_size:
            break
        if next_id <= cursor:
            raise CommandError("Team catalog cursor failed to advance")
        cursor = next_id
    return eligible



def saved_api_native_team_facts(api_team_id):
    """Only exact source-native team IDs in HTTP-200 stored archive observations.

    Accept explicit team objects from a narrow endpoint allowlist; never use
    player IDs, observation labels or inferred aliases as team identity.
    Conflicting native names/countries fail closed.
    """
    api = Provider.objects.filter(slug="api_football").first()
    if api is None:
        return None, "NO_API_PROVIDER"
    allowed = ("/teams", "/teams/statistics", "/players/squads")
    rows = ProviderArchiveEntityObservation.objects.filter(
        provider=api, receipt__endpoint__in=allowed,
        receipt__http_status=200, entity_type="team",
        external_id=str(api_team_id),
    ).order_by("-pk").values("data", "receipt__endpoint")[:100]
    names, countries, endpoints = set(), set(), set()
    for row in rows:
        data = row["data"] if isinstance(row["data"], dict) else {}
        obj = data.get("team")
        if not isinstance(obj, dict) or type(obj.get("id")) is not int:
            continue
        if str(obj["id"]) != str(api_team_id):
            continue
        endpoints.add(row["receipt__endpoint"])
        name = obj.get("name")
        if isinstance(name, str) and name.strip():
            names.add(name.strip().casefold())
        country = obj.get("country")
        if isinstance(country, str) and country.strip():
            countries.add(country.strip().casefold())
    if len(names) > 1 or len(countries) > 1:
        return None, "API_NATIVE_FACT_CONFLICT"
    if not names:
        return None, "NO_API_NATIVE_TEAM_FACT"
    from provider_data.services.bsd_team_first_identity import _country_facts
    return {"name":next(iter(names)), "country":_country_facts(next(iter(countries)) if countries else ""),
            "endpoints":sorted(endpoints)}, "OK"


def independent_anchor_proof(bsd, sid, cid):
    """Evidence outside kickoff/score candidate matching; no inferred name link.

    Verified fixture IDs are a separate curated source, and two distinct
    opponents plus country or verified tournament must agree. A missing
    source-native team catalog or API native identity fails closed.
    """
    from django.contrib.contenttypes.models import ContentType
    team_ct = ContentType.objects.get_for_model(Team)
    tournament_ct = ContentType.objects.get_for_model(Tournament)
    source = ProviderEntityLink.objects.filter(
        provider=bsd, entity_type="team", external_id=sid
    ).first()
    if source is None:
        return "NO_BSD_TEAM_ROW", None
    if source.decision in ("rejected", "ambiguous"):
        return "SOURCE_BLOCKED", None
    if source.canonical_object_id is not None and (
        source.canonical_content_type_id != team_ct.pk or
        source.canonical_object_id != cid
    ):
        return "SOURCE_CANONICAL_CONFLICT", None
    if source.is_verified:
        return ("ALREADY_VERIFIED", None) if (
            source.canonical_content_type_id == team_ct.pk and
            source.canonical_object_id == cid and source.decision == "accepted"
        ) else ("SOURCE_VERIFIED_CONFLICT", None)
    if ProviderEntityLink.objects.filter(
        provider=bsd, entity_type="team", is_verified=True,
        decision="accepted", canonical_content_type=team_ct,
        canonical_object_id=cid,
    ).exclude(pk=source.pk).exists():
        return "REVERSE_VERIFIED_CONFLICT", None
    api = list(ExternalTeamId.objects.filter(
        provider="api_football", team_id=cid
    ).select_related("team")[:2])
    if len(api) != 1:
        return "API_NATIVE_ID_NOT_UNIQUE", None
    target = api[0].team
    src_league = ProviderEntityLink.objects.filter(
        provider=bsd, entity_type="tournament",
        external_id=source.parent_external_id,
    ).first()
    if category_conflict(source.external_name,
                         src_league.external_name if src_league else "", target):
        return "TEAM_CATEGORY_CONFLICT", None
    official, reason = saved_api_native_team_facts(api[0].external_id)
    if official is None:
        return reason, None
    src_country = _league_country(src_league)
    dst_country = _country_facts(target.country_code)
    native_country = official["country"]
    target_facts = (dst_country[0] | native_country[0],
                    dst_country[1] | native_country[1])
    country_ok, country_conflict = _country_comparison(src_country, target_facts)
    if country_conflict:
        return "COUNTRY_CONFLICT", None
    league_ok = bool(src_league and src_league.is_verified
                     and src_league.decision == "accepted"
                     and src_league.canonical_content_type_id == tournament_ct.pk
                     and Match.objects.filter(tournament_id=src_league.canonical_object_id)
                         .filter(Q(home_team_id=cid) | Q(away_team_id=cid)).exists())
    if not (country_ok or league_ok):
        return "NO_INDEPENDENT_COUNTRY_OR_TOURNAMENT", None
    from provider_data.services.bsd_identity import strict_bsd_identity
    proof = set()
    opponents = set()
    contradiction = False
    links = ProviderMatchLink.objects.filter(
        provider=bsd, is_safe=True, is_verified=True
    ).filter(
        Q(external_home_team_id=sid) |
        __import__("django.db.models", fromlist=["Q"]).Q(external_away_team_id=sid)
    ).select_related("match", "match__home_team", "match__away_team")
    for link in links.iterator(chunk_size=200):
        if not strict_bsd_identity(link):
            continue
        is_home = str(link.external_home_team_id) == sid
        actual = link.match.home_team_id if is_home else link.match.away_team_id
        if actual != cid:
            contradiction = True
            break
        proof.add(link.match_id)
        opponents.add(link.match.away_team_id if is_home else link.match.home_team_id)
    if contradiction:
        return "VERIFIED_FIXTURE_CONTRADICTION", None
    if len(proof) < 2 or len(opponents) < 2:
        return "INSUFFICIENT_STRICT_FIXTURE_ANCHORS", None
    return "ANCHOR_PROVEN", {"link_id": source.pk, "bsd_team_id":sid,
                            "canonical_team_id":cid, "api_team_id":str(api[0].external_id),
                            "strict_fixture_ids":sorted(proof)[:8],
                            "strict_fixture_count":len(proof),
                            "country_proof":country_ok,"tournament_proof":league_ok}



class Command(BaseCommand):
    help = "Offline BSD graph candidate + independent catalog verified linking"

    def add_arguments(self, parser):
        parser.add_argument("--training-after-id", type=int, default=0)
        parser.add_argument("--holdout-after-id", type=int, default=6049)
        parser.add_argument("--limit", type=int, default=2000)
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--expected-ready", type=int)
        parser.add_argument("--expected-ids", default="")

    def handle(self, *args, **opts):
        if opts["limit"] < 1 or opts["limit"] > 2000 or min(
            opts["training_after_id"], opts["holdout_after_id"]
        ) < 0:
            raise CommandError("Invalid bounded page")
        if opts["apply"] and (
            opts["expected_ready"] is None or not opts["expected_ids"]
        ):
            raise CommandError("APPLY needs --expected-ready and --expected-ids from PREVIEW")
        bsd = Provider.objects.get(slug="bsd_football")

        def load(after):
            rows = ProviderEntityLink.objects.filter(
                provider=bsd, entity_type="match", pk__gt=after,
            ).order_by("pk").values("pk", "external_id", "evidence")[:opts["limit"]]
            return list(rows)

        training_rows, holdout_rows = load(opts["training_after_id"]), load(opts["holdout_after_id"])
        training = [e for row in training_rows if (e := parse_event(row))]
        used_ids = {e["id"] for e in training}
        holdout = [e for row in holdout_rows if (e := parse_event(row))
                   and e["id"] not in used_ids]
        discovered = graph_proposals(training, canonical_matches(training))
        graph = discovered["club_candidates"]
        validation = heldout_validation(holdout, canonical_matches(holdout), graph)
        passed = {item["bsd_team_id"]: item for item in validation if item["passed"]}
        linked = independent_catalog_matches(set(passed)) if passed else {}
        verified = []
        anchored = []
        reasons = Counter()
        stats = Counter()
        stats["training_events"] = len(training)
        stats["holdout_events"] = len(holdout)
        stats["graph_candidates"] = len(graph)
        stats["holdout_passed"] = len(passed)
        stats["independent_catalog_proof"] = len(linked)
        for item in graph:
            sid, cid = item["bsd_team_id"], int(item["canonical_team_id"])
            if sid not in passed:
                stats["holdout_rejected"] += 1
                continue
            native_proof = linked.get(sid)
            if native_proof is None or native_proof["canonical_team_id"] != cid:
                reason, anchor = independent_anchor_proof(bsd, sid, cid)
                reasons[reason] += 1
                if reason == "ANCHOR_PROVEN":
                    anchored.append(anchor)
                else:
                    stats["catalog_rejected"] += 1
                continue
            verified.append(native_proof)
        verified.sort(key=lambda x: x["bsd_team_id"])
        ids = ",".join(str(x["bsd_team_id"]) for x in verified)
        stats["ready"] = len(verified)
        stats["anchor_proven_shadow"] = len(anchored)
        stats["http"] = 0
        self.stdout.write("BSD GRAPH VERIFIED PREVIEW: " +
                          " ".join(f"{k}={v}" for k,v in sorted(stats.items())))
        self.stdout.write("READY_IDS=" + (ids or "NONE"))
        self.stdout.write("INDEPENDENT_REASONS=" + repr(dict(sorted(reasons.items()))))
        for item in anchored[:10]:
            self.stdout.write("ANCHOR_SHADOW " + repr(item))
        for item in verified[:10]:
            self.stdout.write("INDEPENDENT_PROOF: BSD=%s API=%s canonical=%s country=%s tournament=%s" %
                              (item["bsd_team_id"], item["api_football_team_id"],
                               item["canonical_team_id"], item["country"] or "-",
                               item["canonical_tournament_id"] or "-"))
        if not opts["apply"]:
            self.stdout.write("MODE=PREVIEW HTTP=0 DB_WRITES=0 VPS=UNTOUCHED")
            return
        if opts["expected_ready"] != len(verified) or opts["expected_ids"] != (ids or "NONE"):
            raise CommandError("Candidate set changed since preview: NO WRITES")
        if not verified:
            self.stdout.write("APPLY_SKIPPED=NO_NEW_VERIFIED")
            return
        # Existing independent provider-ID writer guards country/category,
        # alias uniqueness, reverse identity and concurrent row changes.
        with transaction.atomic():
            Provider.objects.select_for_update().get(pk=bsd.pk)
            result = apply_team_first(verified)
            if result.get("linked", 0) != len(verified):
                raise CommandError("Atomic apply aborted: evidence changed or collision")
        self.stdout.write("NEW_VERIFIED=%d HTTP=0 VPS=UNTOUCHED" % result["linked"])
