"""Verify BSD/API club identities across a full anchored tournament.

A score/time graph proposes edges but cannot authorize promotion by itself.
Promote only when three separate fixtures connect the unknown club to three
ALREADY VERIFIED opponent clubs, in a verified tournament, with consistent
source country and no competing mappings. No provider HTTP.
"""
from collections import Counter, defaultdict
from datetime import timedelta
from hashlib import sha256
import json

from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Q

from football.models import Match, Team, Tournament, ExternalTeamId
from provider_data.models import Provider, ProviderEntityLink
from provider_data.services.bsd_team_first_identity import (
    _country_comparison, _country_facts, _league_country, category_conflict,
)
from provider_data.management.commands.verify_bsd_graph_teams import parse_event


def propose(edges, anchors, *, min_witnesses=3):
    """Edges=(bsd_home,bsd_away,api_home,api_away,match_id).

    Each unverified BSD club must face >=3 different verified BSD opponents.
    Opponent identity is known BEFORE this inference. Never iteratively use
    newly inferred links as independent witness anchors.
    """
    matches = defaultdict(lambda: defaultdict(set))
    witnesses = defaultdict(lambda: defaultdict(set))
    conflicts = defaultdict(set)
    for bh, ba, ah, aa, mid in edges:
        for source, other, target, opposite in ((bh,ba,ah,aa),(ba,bh,aa,ah)):
            if source in anchors:
                if anchors[source] != target:
                    conflicts[source].add(target)
                continue
            matches[source][target].add(mid)
            if anchors.get(other) == opposite:
                witnesses[source][target].add(other)
    # Any contradictory established anchor fails the entire tournament closed.
    if conflicts:
        raise CommandError("Verified team anchor contradicts tournament graph")
    # A different target anywhere in the full graph vetoes the source.
    preliminary = {}
    reasons = Counter()
    for source, targets in matches.items():
        if len(targets) != 1:
            reasons["competing_targets"] += 1
            continue
        target, fixture_ids = next(iter(targets.items()))
        if len(fixture_ids) < min_witnesses or len(witnesses[source][target]) < min_witnesses:
            reasons["insufficient_independent_opponents"] += 1
            continue
        if target in set(anchors.values()):
            reasons["verified_reverse_conflict"] += 1
            continue
        preliminary[source] = (target, fixture_ids, witnesses[source][target])
    reverse = defaultdict(set)
    for source, (target, _, _) in preliminary.items():
        reverse[target].add(source)
    result = []
    for source, (target, mids, opponents) in preliminary.items():
        if len(reverse[target]) != 1:
            reasons["reverse_collision"] += 1
            continue
        result.append({"bsd_team_id": source, "canonical_team_id": int(target),
                       "fixture_ids": sorted(mids), "witnesses": sorted(opponents)})
    return sorted(result, key=lambda p:p["bsd_team_id"]), dict(reasons)


def native_ids(tournament_id, *, max_rows):
    bsd = Provider.objects.get(slug="bsd_football")
    tournament_ct = ContentType.objects.get_for_model(Tournament)
    team_ct = ContentType.objects.get_for_model(Team)
    leagues = list(ProviderEntityLink.objects.filter(
        provider=bsd, entity_type="tournament", is_verified=True,
        decision="accepted", canonical_content_type=tournament_ct,
        canonical_object_id=tournament_id,
    ).values_list("external_id", flat=True)[:2])
    if len(leagues) != 1:
        raise CommandError("Tournament must have exactly one verified BSD ID")
    league = str(leagues[0])
    rows = list(ProviderEntityLink.objects.filter(
        provider=bsd, entity_type="match",
        evidence__league_id__in=[league, int(league)] if league.isdecimal() else [league],
    ).order_by("pk").values("external_id", "evidence")[:max_rows + 1])
    if len(rows) > max_rows:
        raise CommandError(f"Tournament exceeds --max-rows={max_rows}; refusing partial inference")
    anchors = dict(ProviderEntityLink.objects.filter(
        provider=bsd, entity_type="team", is_verified=True,
        decision="accepted", canonical_content_type=team_ct,
    ).values_list("external_id", "canonical_object_id"))
    return bsd, league, [e for row in rows if (e:=parse_event(row))], {
        str(k):str(v) for k,v in anchors.items()
    }


def evaluate(tournament_id, max_rows):
    bsd, league_id, events, anchors = native_ids(tournament_id, max_rows=max_rows)
    if not events:
        return [], Counter({"events":0})
    start = min(e["kickoff"] for e in events) - timedelta(minutes=2)
    end = max(e["kickoff"] for e in events) + timedelta(minutes=2)
    targets = list(Match.objects.filter(
        tournament_id=tournament_id, status="finished",
        start_timestamp__gte=start, start_timestamp__lte=end,
    ).values("id","home_team_id","away_team_id",
             "home_score","away_score","start_timestamp"))
    # Cross-source candidate identity is unique in the WHOLE anchored tournament.
    indexed = defaultdict(list)
    for m in targets:
        if m["home_score"] is None or m["away_score"] is None:
            continue
        # Minute bucket plus neighbor buckets handles +/-120sec.
        dt = int(m["start_timestamp"].timestamp() // 60)
        for minute in range(dt-2,dt+3):
            indexed[(minute,m["home_score"],m["away_score"])].append(m)
    edges, claimed = [], defaultdict(set)
    for event in events:
        minute = int(event["kickoff"].timestamp() // 60)
        possibilities = [m for m in indexed.get((minute,*event["score"]),[])
                         if abs((event["kickoff"]-m["start_timestamp"]).total_seconds()) <= 120]
        if len(possibilities) == 1:
            m = possibilities[0]
            claimed[m["id"]].add(event["id"])
            edges.append((event,m))
    oriented = [
        (e["home"],e["away"],str(m["home_team_id"]),str(m["away_team_id"]),str(m["id"]))
        for e,m in edges if len(claimed[m["id"]]) == 1
    ]
    proposals, reasons = propose(oriented, anchors)
    tournament_link = ProviderEntityLink.objects.get(
        provider=bsd, entity_type="tournament", external_id=league_id
    )
    country = _league_country(tournament_link)
    team_ct = ContentType.objects.get_for_model(Team)
    accepted = []
    counters = Counter(reasons)
    for item in proposals:
        sid, tid = item["bsd_team_id"], item["canonical_team_id"]
        source = ProviderEntityLink.objects.filter(
            provider=bsd, entity_type="team", external_id=sid
        ).first()
        if source is None or source.decision in ("rejected","ambiguous"):
            counters["source_missing_or_blocked"] += 1
            continue
        if source.is_verified or source.canonical_object_id is not None:
            counters["already_claimed_or_conflicted"] += 1
            continue
        # A club may participate in multiple tournaments. The catalog
        # parent is a provenance hint, never a negative identity assertion.
        # Graph evidence still needs verified opponents, reciprocal
        # uniqueness, country and category checks.
        target = Team.objects.filter(pk=tid).first()
        if target is None or category_conflict(source.external_name, tournament_link.external_name, target):
            counters["category_conflict"] += 1
            continue
        dst = _country_facts(target.country_code)
        agreement, contradiction = _country_comparison(country, dst)
        if contradiction or not agreement:
            counters["country_unproven_or_conflicting"] += 1
            continue
        if not ExternalTeamId.objects.filter(provider="api_football",team_id=tid).exists():
            counters["missing_api_native_identifier"] += 1
            continue
        if ProviderEntityLink.objects.filter(
            provider=bsd, entity_type="team", is_verified=True,
            decision="accepted", canonical_content_type=team_ct,
            canonical_object_id=tid,
        ).exclude(pk=source.pk).exists():
            counters["reverse_conflict"] += 1
            continue
        item["source_pk"] = source.pk
        accepted.append(item)
    counters["events"] = len(events)
    counters["unique_match_edges"] = len(oriented)
    counters["graph_proposals"] = len(proposals)
    counters["ready"] = len(accepted)
    return accepted, counters


def fingerprint(rows):
    payload = [(r["bsd_team_id"],r["canonical_team_id"],r["source_pk"],
                r["fixture_ids"],r["witnesses"]) for r in rows]
    return sha256(json.dumps(payload,sort_keys=True).encode()).hexdigest()


class Command(BaseCommand):
    help = "Full anchored BSD tournament graph with three independent opponent witnesses"

    def add_arguments(self, parser):
        parser.add_argument("--tournament-id",type=int,required=True)
        parser.add_argument("--max-rows",type=int,default=200000)
        parser.add_argument("--apply",action="store_true")
        parser.add_argument("--expected-fingerprint",default="")

    def handle(self,*args,**options):
        tid, limit = options["tournament_id"],options["max_rows"]
        if tid <= 0 or not 1 <= limit <= 200000:
            raise CommandError("Invalid tournament ID or max rows")
        if options["apply"] and not options["expected_fingerprint"]:
            raise CommandError("APPLY requires exact PREVIEW fingerprint")
        candidates, counts = evaluate(tid, limit)
        digest = fingerprint(candidates)
        self.stdout.write("BSD FULL TOURNAMENT: "+repr(dict(sorted(counts.items()))))
        self.stdout.write("FINGERPRINT="+digest)
        for item in candidates[:25]:
            self.stdout.write("READY "+repr({
                "bsd":item["bsd_team_id"],"canonical":item["canonical_team_id"],
                "matches":len(item["fixture_ids"]),"verified_opponents":len(item["witnesses"])
            }))
        if not options["apply"]:
            self.stdout.write("MODE=PREVIEW HTTP=0 DB_WRITES=0 VPS=UNTOUCHED")
            return
        if digest != options["expected_fingerprint"]:
            raise CommandError("Changed candidate set; no writes")
        if not candidates:
            self.stdout.write("NEW_VERIFIED=0")
            return
        bsd = Provider.objects.get(slug="bsd_football")
        ct = ContentType.objects.get_for_model(Team)
        with transaction.atomic():
            Provider.objects.select_for_update().get(pk=bsd.pk)
            fresh, fresh_counts = evaluate(tid,limit)
            if fingerprint(fresh) != digest:
                raise CommandError("Evidence changed under lock; rollback")
            for item in fresh:
                row = ProviderEntityLink.objects.select_for_update().get(pk=item["source_pk"])
                if row.is_verified or row.canonical_object_id is not None:
                    raise CommandError("Concurrent identity claim; rollback")
                row.canonical_content_type = ct
                row.canonical_object_id = item["canonical_team_id"]
                row.decision = "accepted"
                row.resolution_method = "provider_id"
                row.is_verified = True
                row.confidence = 1.0
                row.evidence = {**(row.evidence or {}), "verified_rule":"bsd_tournament_verified_opponents_v1",
                    "tournament_id":tid,"proof_fixtures":item["fixture_ids"][:12],
                    "verified_opponents":item["witnesses"][:12]}
                row.save()
        self.stdout.write("NEW_VERIFIED=%d HTTP=0 VPS=UNTOUCHED" % len(candidates))
