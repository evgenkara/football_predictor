"""Constrained tournament graph matching, offline and fail-closed.

Only anchored tournament IDs are considered. A match fingerprint by itself is
not identity proof. Unique opponent graph solutions require preexisting
verified team anchors and an independently verified tournament.
"""
from collections import Counter, defaultdict
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q
from football.models import Match, Team, Tournament
from django.contrib.contenttypes.models import ContentType
from provider_data.models import Provider, ProviderEntityLink, ProviderMatchLink
from provider_data.management.commands.verify_bsd_graph_teams import parse_event


def solve_graph(edges, anchors, *, min_degree=3):
    """Find the unique oriented graph isomorphism by constraint propagation.

    edges: (source_home,source_away,target_home,target_away,match_id) candidate
    records, already filtered by tournament, season, kickoff and result.
    Weak edges never create a verified identity; conflicting options veto.
    """
    options = defaultdict(lambda: defaultdict(set))
    for sh, sa, th, ta, mid in edges:
        options[sh][th].add(mid)
        options[sa][ta].add(mid)
    decisions, rejected = {}, Counter()
    for src, mapping in options.items():
        if src in anchors:
            if set(mapping) != {anchors[src]}:
                rejected["anchor_conflict"] += 1
            continue
        if len(mapping) != 1:
            rejected["multiple_targets"] += 1
            continue
        target, matches = next(iter(mapping.items()))
        if len(matches) < min_degree:
            rejected["insufficient_matches"] += 1
            continue
        decisions[src] = target
    reverse = defaultdict(set)
    for source, target in decisions.items():
        reverse[target].add(source)
    unique = {s:t for s,t in decisions.items()
              if len(reverse[t]) == 1 and t not in set(anchors.values())}
    rejected["reverse_collision"] += len(decisions) - len(unique)
    return unique, dict(rejected)


class Command(BaseCommand):
    help = "Offline verified-tournament constrained graph; PREVIEW ONLY"

    def add_arguments(self, parser):
        parser.add_argument("--tournament-id", type=int, required=True)
        parser.add_argument("--limit", type=int, default=2000)
        parser.add_argument("--after-id", type=int, default=0)

    def handle(self, *args, **o):
        if o["limit"] not in range(1,5001) or o["after_id"] < 0:
            raise CommandError("limit must be 1..5000, after-id >= 0")
        bsd = Provider.objects.get(slug="bsd_football")
        tournament_ct = ContentType.objects.get_for_model(Tournament)
        team_ct = ContentType.objects.get_for_model(Team)
        tournament_links = list(ProviderEntityLink.objects.filter(
            provider=bsd, entity_type="tournament", is_verified=True,
            decision="accepted", canonical_content_type=tournament_ct,
            canonical_object_id=o["tournament_id"],
        ).values_list("external_id", flat=True))
        if len(tournament_links) != 1:
            raise CommandError("Requires one independently VERIFIED BSD tournament anchor")
        bsd_tournament = str(tournament_links[0])
        anchors = dict(ProviderEntityLink.objects.filter(
            provider=bsd, entity_type="team", is_verified=True,
            decision="accepted", canonical_content_type=team_ct,
        ).values_list("external_id", "canonical_object_id"))
        anchors = {str(k):str(v) for k,v in anchors.items()}
        pages = ProviderEntityLink.objects.filter(
            provider=bsd, entity_type="match", pk__gt=o["after_id"],
            evidence__league_id__in=([bsd_tournament, int(bsd_tournament)] if bsd_tournament.isdecimal() else [bsd_tournament]),
        ).order_by("pk").values("pk","external_id","evidence")[:o["limit"]]
        source_rows = list(pages)
        events = [e for row in source_rows if (e := parse_event(row))]
        if not events:
            self.stdout.write("TOURNAMENT GRAPH: eligible=0 ready=0 HTTP=0 DB_WRITES=0")
            return
        start = min(e["kickoff"] for e in events) - timedelta(minutes=2)
        end = max(e["kickoff"] for e in events) + timedelta(minutes=2)
        targets = list(Match.objects.filter(
            tournament_id=o["tournament_id"], status="finished",
            start_timestamp__gte=start, start_timestamp__lte=end,
        ).values("id","home_team_id","away_team_id",
                 "home_score","away_score","start_timestamp"))
        edges = []
        matched_sources, matched_targets = defaultdict(set), defaultdict(set)
        for e in events:
            for m in targets:
                if (e["score"] != (m["home_score"],m["away_score"]) or
                    abs((e["kickoff"] - m["start_timestamp"]).total_seconds()) > 120):
                    continue
                matched_sources[e["id"]].add(m["id"])
                matched_targets[m["id"]].add(e["id"])
                edges.append((e,m))
        unique_events = [(e,m) for e,m in edges if
                         len(matched_sources[e["id"]]) == 1 and
                         len(matched_targets[m["id"]]) == 1]
        oriented = [(e["home"],e["away"],str(m["home_team_id"]),
                     str(m["away_team_id"]),str(m["id"])) for e,m in unique_events]
        decisions, rejected = solve_graph(oriented, anchors)\n        if rejected.get("anchor_conflict"):\n            # A conflicting established identity invalidates this whole graph page.\n            decisions = {}\n            rejected["page_blocked_by_anchor_conflict"] = 1
        # Graph edges are not independent proof. No link can be written here.
        self.stdout.write("TOURNAMENT GRAPH: tournament=%d bsd_tournament=%s scanned=%d next_after_id=%d candidate_fixtures=%d unique_fixtures=%d unique_team_hypotheses=%d anchors=%d reasons=%s HTTP=0 DB_WRITES=0 VPS=UNTOUCHED" %
            (o["tournament_id"],bsd_tournament,len(source_rows),
             source_rows[-1]["pk"] if source_rows else o["after_id"],
             len(edges),len(unique_events),len(decisions),len(anchors),rejected))
        for sid,tid in sorted(decisions.items())[:20]:
            self.stdout.write("TOURNAMENT_SHADOW BSD=%s canonical=%s" % (sid,tid))
