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

from football.models import Match
from provider_data.models import Provider, ProviderEntityLink
from provider_data.services.bsd_team_first_identity import (
    team_first_candidates, apply_team_first,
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
                stats["catalog_rejected"] += 1
                continue
            verified.append(native_proof)
        verified.sort(key=lambda x: x["bsd_team_id"])
        ids = ",".join(str(x["bsd_team_id"]) for x in verified)
        stats["ready"] = len(verified)
        stats["http"] = 0
        self.stdout.write("BSD GRAPH VERIFIED PREVIEW: " +
                          " ".join(f"{k}={v}" for k,v in sorted(stats.items())))
        self.stdout.write("READY_IDS=" + (ids or "NONE"))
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
