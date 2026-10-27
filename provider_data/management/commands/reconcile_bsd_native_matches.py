"""Bounded, offline BSD -> API-Football fixture matching by verified native IDs.

No historical month spool or fuzzy names. Keyset-page the saved BSD event
catalog, then query canonical Match only for verified oriented team pairs
within +/- 300 seconds. Tournament must already be independently verified.
The existing strict importer validates every candidate before insert.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Exists, OuterRef

from football.models import Match
from provider_data.management.commands.import_bsd_verified_team_pair_matches import (
    BSD_FINAL_STATUSES, _native, _validate,
)
from provider_data.management.commands.resolve_bsd_global_identity import (
    parse_dt, verified_bsd_team_anchors, verified_bsd_tournament_anchors,
)
from provider_data.models import Provider, ProviderEntityLink, ProviderMatchLink
from django.contrib.contenttypes.models import ContentType
from football.models import Team, Tournament


WINDOW = timedelta(minutes=5)


def _native_filter_values(keys):
    """Accept stored JSON string and JSON number native IDs, without aliasing."""
    values = set()
    for key in keys:
        if not key:
            continue
        values.add(key)
        if key.isdecimal():
            values.add(int(key))
    return list(values)


def _one_to_one(anchors):
    """Exclude both forward and reverse identity collisions."""
    reverse = defaultdict(set)
    for native, targets in anchors.items():
        if len(targets) == 1:
            reverse[next(iter(targets))].add(native)
    return {
        native: next(iter(targets))
        for native, targets in anchors.items()
        if len(targets) == 1 and reverse[next(iter(targets))] == {native}
    }


def _source_collisions(provider, proposed):
    """One bounded-pair SQL scan detects competing BSD fixtures across pages.

    Source ID collisions are tested against ALL BSD matches, not just the
    current page. For each oriented native pair, require one BSD event in
    the canonical +/-5-minute window. Never pick the first of duplicates.
    """
    if not proposed:
        return set()
    by_pair = defaultdict(list)
    homes, aways = set(), set()
    for p in proposed:
        h, a = p["pair"]
        by_pair[h, a].append(p)
        for value, dest in ((h, homes), (a, aways)):
            dest.add(value)
            dest.add(int(value))

    others = ProviderEntityLink.objects.filter(
        provider=provider, entity_type="match",
        evidence__home_team_id__in=list(homes),
        evidence__away_team_id__in=list(aways),
    ).values_list("pk", "evidence").iterator(chunk_size=1000)
    conflicts = set()
    for pk, evidence in others:
        if not isinstance(evidence, dict):
            continue
        pair = (_native(evidence.get("home_team_id")),
                _native(evidence.get("away_team_id")))
        proposals = by_pair.get(pair, ())
        if not proposals:
            continue
        dt = parse_dt(evidence.get("kickoff"))
        if dt is None:
            continue
        for item in proposals:
            if pk != item["source_pk"] and abs(
                (dt - item["canonical_kickoff"]).total_seconds()
            ) <= 300:
                conflicts.add(item["source_pk"])
    return conflicts


def run_page(*, after_id=0, limit=1000, apply=False, expected_ready=None, eligible_only=False, unclaimed_only=False):
    if type(after_id) is not int or after_id < 0:
        raise ValueError("after_id must be >= 0")
    if type(limit) is not int or not 1 <= limit <= 5000:
        raise ValueError("limit must be 1..5000")
    if apply and (type(expected_ready) is not int or expected_ready < 0):
        raise ValueError("--apply requires --expected-ready from preview")

    bsd = Provider.objects.get(slug="bsd_football")
    team_map = _one_to_one(verified_bsd_team_anchors(bsd))
    league_map = _one_to_one(verified_bsd_tournament_anchors(bsd))
    tct = ContentType.objects.get_for_model(Team)
    lct = ContentType.objects.get_for_model(Tournament)
    count = Counter()
    count["http"] = 0
    count["model_promotions"] = 0

    rows = ProviderEntityLink.objects.filter(
        provider=bsd, entity_type="match", pk__gt=after_id,
    )
    if eligible_only:
        # One database-side JSON filter over saved native identifiers.
        # No 735-month walk, no unproven leagues/clubs, no provider HTTP.
        # Both JSON strings and JSON integers are supported.
        if not team_map or not league_map:
            rows = rows.none()
        else:
            native_teams = _native_filter_values(team_map.keys())
            native_leagues = _native_filter_values(league_map.keys())
            rows = rows.filter(
                evidence__home_team_id__in=native_teams,
                evidence__away_team_id__in=native_teams,
                evidence__league_id__in=native_leagues,
            )
    if unclaimed_only:
        # The native match ID is unique within the BSD provider.
        # Use the indexed (provider, external_match_id) key to skip all
        # pre-existing claims, including old unverified or unsafe links.
        # Never rewrite or silently upgrade those legacy associations.
        claimed = ProviderMatchLink.objects.filter(
            provider=bsd, external_match_id=OuterRef("external_id"),
        )
        rows = rows.alias(_bsd_claimed=Exists(claimed)).filter(
            _bsd_claimed=False,
        )
    page = list(rows.order_by("pk").values(
        "pk", "external_id", "decision", "evidence",
    )[:limit])
    count["eligible_only"] = int(eligible_only)
    count["unclaimed_only"] = int(unclaimed_only)
    count["scanned"] = len(page)
    count["next_after_id"] = page[-1]["pk"] if page else after_id
    count["verified_team_anchors"] = len(team_map)
    count["verified_tournament_anchors"] = len(league_map)

    # Fast range rejection avoids needless canonical queries for BSD
    # fixtures from decades not represented by the canonical catalog.
    bounds = Match.objects.order_by("start_timestamp").values_list(
        "start_timestamp", flat=True,
    )
    earliest, latest = bounds.first(), bounds.last()
    proposals = []
    for source in page:
        if source["decision"] in ("rejected", "ambiguous"):
            count["manual_block"] += 1
            continue
        evidence = source["evidence"]
        if not isinstance(evidence, dict):
            count["bad_evidence"] += 1
            continue
        h = _native(evidence.get("home_team_id"))
        a = _native(evidence.get("away_team_id"))
        league = _native(evidence.get("league_id"))
        if not h or not a or h == a or h not in team_map or a not in team_map:
            count["unverified_pair"] += 1
            continue
        if not league or league not in league_map:
            count["unverified_tournament"] += 1
            continue
        when = parse_dt(evidence.get("kickoff"))
        if when is None:
            count["bad_kickoff"] += 1
            continue
        if (earliest is None or latest is None
                or when < earliest - WINDOW or when > latest + WINDOW):
            count["outside_canonical_range"] += 1
            continue
        pair_qs = list(Match.objects.filter(
            home_team_id=team_map[h], away_team_id=team_map[a],
            start_timestamp__gte=when - WINDOW,
            start_timestamp__lte=when + WINDOW,
        ).order_by("pk").values(
            "id", "tournament_id", "start_timestamp",
            "status", "home_score", "away_score",
        )[:2])
        if not pair_qs:
            count["no_pair_at_kickoff"] += 1
            continue
        if len(pair_qs) != 1:
            count["ambiguous_canonical_pair"] += 1
            continue
        match = pair_qs[0]
        if match["tournament_id"] != league_map[league]:
            count["tournament_conflict"] += 1
            continue

        delta = round(abs((match["start_timestamp"] - when).total_seconds()))
        source_final = str(evidence.get("status") or "").strip().lower() in BSD_FINAL_STATUSES
        scores = (evidence.get("home_score"), evidence.get("away_score"))
        # A stale BSD 'notstarted' snapshot is not a contrary FINAL score.
        score_match = None
        if source_final and match["status"] == "finished":
            try:
                if all(str(x).isdigit() for x in scores):
                    score_match = (tuple(map(int, scores)) ==
                                   (match["home_score"], match["away_score"]))
            except (TypeError, ValueError):
                pass

        item = {
            "external_match_id": _native(source["external_id"]),
            "canonical_match_id": match["id"],
            "external_home_team_id": h,
            "external_away_team_id": a,
            "external_tournament_id": league,
            "source_kickoff": when.isoformat(),
            "canonical_home_team_id": team_map[h],
            "canonical_away_team_id": team_map[a],
            "source_home_score": scores[0],
            "source_away_score": scores[1],
            "team_pair_verified": True,
            "id_hits": 2,
            "kickoff_delta_seconds": delta,
            "score_match": score_match,
        }
        count["canonical_pair_candidates"] += 1
        proposals.append({
            "source_pk": source["pk"], "pair": (h, a),
            "canonical_kickoff": match["start_timestamp"],
            "match_id": match["id"], "item": item,
        })

    match_counts = Counter(p["match_id"] for p in proposals)
    collisions = set() if apply else _source_collisions(bsd, proposals)
    # Apply is one serialized bounded transaction; no spool or async work.
    with transaction.atomic():
        if apply:
            Provider.objects.select_for_update().get(pk=bsd.pk)
            # Re-check competing source events while holding our writer lock.
            collisions = _source_collisions(bsd, proposals)
        ready = []
        for p in proposals:
            if match_counts[p["match_id"]] != 1 or p["source_pk"] in collisions:
                count["source_or_target_collision"] += 1
                continue
            decision, attrs = _validate(
                p["item"], bsd, team_ct=tct, league_ct=lct,
            )
            if decision == "ready":
                ready.append(attrs)
            else:
                count[decision] += 1
        count["ready"] = len(ready)
        if apply:
            if len(ready) != expected_ready:
                raise CommandError(
                    f"Ready changed: expected={expected_ready} actual={len(ready)}; no DB changes"
                )
            for attrs in ready:
                ProviderMatchLink.objects.create(**attrs)
                count["linked"] += 1

    return dict(sorted(count.items()))


class Command(BaseCommand):
    help = "Offline native-ID BSD fixture identity, bounded PK page; preview by default"

    def add_arguments(self, parser):
        parser.add_argument("--after-id", type=int, default=0)
        parser.add_argument("--limit", type=int, default=1000)
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--expected-ready", type=int)
        parser.add_argument("--eligible-only", action="store_true")
        parser.add_argument("--unclaimed-only", action="store_true")

    def handle(self, *args, **options):
        try:
            result = run_page(
                after_id=options["after_id"],
                limit=options["limit"],
                apply=options["apply"],
                expected_ready=options["expected_ready"],
                eligible_only=options["eligible_only"],
                unclaimed_only=options["unclaimed_only"],
            )
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write("BSD TARGETED MATCH REGISTRY: " +
                          " ".join(f"{k}={v}" for k, v in result.items()))
        self.stdout.write("HTTP=0 QUOTA_DEBITS=0 MODEL_PROMOTIONS=0 VPS=UNTOUCHED " +
                          ("MODE=APPLY" if options["apply"] else "MODE=PREVIEW DB_WRITES=0"))
