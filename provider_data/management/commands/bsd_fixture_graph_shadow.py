"""Offline BSD/API-Football fixture graph: independent match evidence -> club proposals.

SHADOW ONLY. Results never become trusted identity or prediction inputs.
A same-minute, same-final-score fixture is only a candidate, not proof.
Require unique source/target fixtures and >=3 distinct opponents per team.
"""
from collections import Counter, defaultdict
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError

from football.models import Match
from provider_data.models import ProviderEntityLink, ProviderMatchLink, Provider


def native(value):
    if isinstance(value, bool) or value is None:
        return ""
    return str(value).strip()


def graph_proposals(events, canonicals, *, min_matches=3, min_opponents=3):
    """Pure deterministic graph matching, no DB. Outputs candidate edges ONLY."""
    proposals = []
    by_source, by_target = defaultdict(set), defaultdict(set)
    for e in events:
        if e.get("status") not in ("finished", "ft", "afterpenalties", "afterextratime"):
            continue
        if not (e.get("home") and e.get("away") and e["home"] != e["away"]):
            continue
        if type(e.get("score")) is not tuple or len(e["score"]) != 2:
            continue
        if any(type(x) is not int for x in e["score"]):
            continue
        matches = [m for m in canonicals
                   if m["score"] == e["score"]
                   and abs((m["kickoff"] - e["kickoff"]).total_seconds()) <= 120
                   and m["home"] != m["away"]]
        if len(matches) != 1:
            continue
        m = matches[0]
        proposals.append((e, m))
        by_source[e["id"]].add(m["id"])
        by_target[m["id"]].add(e["id"])
    valid = [(e, m) for e, m in proposals
             if len(by_source[e["id"]]) == 1 and len(by_target[m["id"]]) == 1]
    edges = defaultdict(lambda: defaultdict(lambda: {"matches": set(), "opponents": set()}))
    reverse = defaultdict(set)
    for e, m in valid:
        for bsd, canonical, opponent in (
            (e["home"], m["home"], e["away"]),
            (e["away"], m["away"], e["home"]),
        ):
            proof = edges[bsd][canonical]
            proof["matches"].add(m["id"])
            proof["opponents"].add(opponent)
    for bsd, targets in edges.items():
        for canonical, proof in targets.items():
            if len(proof["matches"]) >= min_matches and len(proof["opponents"]) >= min_opponents:
                reverse[canonical].add(bsd)
    ready = []
    for bsd, targets in edges.items():
        eligible = [(cid, p) for cid, p in targets.items()
                    if len(p["matches"]) >= min_matches
                    and len(p["opponents"]) >= min_opponents]
        # A competing target, even below threshold, is conflicting evidence.
        if len(eligible) != 1 or len(targets) != 1:
            continue
        cid, proof = eligible[0]
        if reverse[cid] != {bsd}:
            continue
        ready.append({"bsd_team_id": bsd, "canonical_team_id": cid,
                      "match_ids": sorted(proof["matches"]),
                      "distinct_opponents": len(proof["opponents"])})
    return {"unique_fixture_candidates": len(valid),
            "rejected_ambiguous_or_score": len(events) - len(valid),
            "club_candidates": sorted(ready, key=lambda x: x["bsd_team_id"])}



def heldout_validation(events, canonicals, proposals, *, min_holdout=3):
    """Independent fixtures; candidate evidence is never training evidence."""
    verdicts = []
    for candidate in proposals:
        sid, cid = str(candidate["bsd_team_id"]), str(candidate["canonical_team_id"])
        trained = set(map(str, candidate["match_ids"]))
        matches, opponents, conflicts = set(), set(), 0
        for event in events:
            if sid not in (event["home"], event["away"]) or event["status"] != "finished":
                continue
            options = [m for m in canonicals if m["score"] == event["score"]
                       and abs((m["kickoff"] - event["kickoff"]).total_seconds()) <= 120]
            if len(options) != 1 or str(options[0]["id"]) in trained:
                continue
            m = options[0]
            destination = str(m["home"] if event["home"] == sid else m["away"])
            if destination != cid:
                conflicts += 1
            else:
                matches.add(str(m["id"]))
                opponents.add(event["away"] if event["home"] == sid else event["home"])
        verdicts.append({
            "bsd_team_id": sid, "canonical_team_id": cid,
            "holdout_matches": len(matches), "holdout_opponents": len(opponents),
            "conflicts": conflicts,
            "passed": len(matches) >= min_holdout and len(opponents) >= 2 and conflicts == 0,
        })
    return verdicts



class Command(BaseCommand):
    help = "Offline bounded fixture-graph BSD identity candidates (SHADOW, never APPLY)"

    def add_arguments(self, parser):
        parser.add_argument("--after-id", type=int, default=0)
        parser.add_argument("--limit", type=int, default=500)
        parser.add_argument("--min-matches", type=int, default=3)
        parser.add_argument("--min-opponents", type=int, default=3)
        parser.add_argument("--holdout-after-id", type=int, default=0)
        parser.add_argument("--holdout-limit", type=int, default=2000)

    def handle(self, *args, **o):
        if not 1 <= o["limit"] <= 2000 or o["after_id"] < 0 or not 1 <= o["holdout_limit"] <= 2000 or o["holdout_after_id"] < 0:
            raise CommandError("limit must be 1..2000 and after-id >= 0")
        if not 3 <= o["min_matches"] <= 30 or not 2 <= o["min_opponents"] <= 30:
            raise CommandError("Evidence thresholds out of range")
        bsd = Provider.objects.get(slug="bsd_football")
        page = list(ProviderEntityLink.objects.filter(
            provider=bsd, entity_type="match", pk__gt=o["after_id"]
        ).order_by("pk").values("pk", "external_id", "evidence")[:o["limit"]])
        events = []
        for row in page:
            ev = row["evidence"] if isinstance(row["evidence"], dict) else {}
            from provider_data.management.commands.resolve_bsd_global_identity import parse_dt
            kickoff = parse_dt(ev.get("kickoff"))
            home, away = native(ev.get("home_team_id")), native(ev.get("away_team_id"))
            try:
                if any(type(x) not in (int, str) or not str(x).isdigit()
                       for x in (ev.get("home_score"), ev.get("away_score"))):
                    continue
                score = (int(ev["home_score"]), int(ev["away_score"]))
            except (ValueError, TypeError):
                continue
            if kickoff and home and away:
                events.append({"id":native(row["external_id"]), "home":home,
                               "away":away, "kickoff":kickoff, "score":score,
                               "status":str(ev.get("status") or "").strip().lower()})
        if not events:
            self.stdout.write(f"BSD GRAPH: scanned={len(page)} next_after_id={page[-1]['pk'] if page else o['after_id']} eligible=0 HTTP=0 DB_WRITES=0")
            return
        start = min(e["kickoff"] for e in events) - timedelta(minutes=2)
        end = max(e["kickoff"] for e in events) + timedelta(minutes=2)
        rows = Match.objects.filter(
            start_timestamp__gte=start, start_timestamp__lte=end,
            status="finished",
        ).values("id","home_team_id","away_team_id","home_score","away_score","start_timestamp")
        # Bounded time window, DB query evaluates only needed fields.
        canonical = [{"id":str(r["id"]), "home":str(r["home_team_id"]),
                      "away":str(r["away_team_id"]), "kickoff":r["start_timestamp"],
                      "score":(r["home_score"],r["away_score"])}
                     for r in rows if r["home_score"] is not None and r["away_score"] is not None]
        found = graph_proposals(events, canonical, min_matches=o["min_matches"],
                                min_opponents=o["min_opponents"])
        # Prevent shadow claims conflicting with existing verified identities.
        from django.contrib.contenttypes.models import ContentType
        from football.models import Team
        ct = ContentType.objects.get_for_model(Team)
        trusted = dict(ProviderEntityLink.objects.filter(
            provider=bsd, entity_type="team", is_verified=True,
            decision="accepted",
        ).values_list("external_id", "canonical_object_id"))
        owners = defaultdict(set)
        for sid, tid in trusted.items():
            owners[tid].add(sid)
        ready = [p for p in found["club_candidates"]
                 if (p["bsd_team_id"] not in trusted or trusted[p["bsd_team_id"]] == int(p["canonical_team_id"]))
                 and owners.get(int(p["canonical_team_id"]), {p["bsd_team_id"]}) == {p["bsd_team_id"]}]
        self.stdout.write("BSD GRAPH: scanned=%d next_after_id=%d unique_fixture_candidates=%d candidate_clubs=%d shadow_clubs=%d HTTP=0 DB_WRITES=0 VPS=UNTOUCHED" %
                          (len(page), page[-1]["pk"] if page else o["after_id"],
                           found["unique_fixture_candidates"], len(found["club_candidates"]), len(ready)))
        for p in ready[:15]:
            self.stdout.write("SHADOW " + str(p))

        # Separate event page, excluding every event used for graph training.
        holdout_rows = list(ProviderEntityLink.objects.filter(
            provider=bsd, entity_type="match", pk__gt=o["holdout_after_id"],
        ).order_by("pk").values("external_id", "evidence")[:o["holdout_limit"]])
        training_ids = {e["id"] for e in events}
        held = []
        for row in holdout_rows:
            ev = row["evidence"] if isinstance(row["evidence"], dict) else {}
            eid = native(row["external_id"])
            if eid in training_ids:
                continue
            kickoff = parse_dt(ev.get("kickoff"))
            h, a = native(ev.get("home_team_id")), native(ev.get("away_team_id"))
            hs, aw = ev.get("home_score"), ev.get("away_score")
            if kickoff and h and a and str(hs).isdigit() and str(aw).isdigit():
                held.append({"id":eid,"home":h,"away":a,"kickoff":kickoff,
                             "score":(int(hs),int(aw)),
                             "status":str(ev.get("status") or "").strip().lower()})
        verified = []
        if held and ready:
            start = min(e["kickoff"] for e in held) - timedelta(minutes=2)
            stop = max(e["kickoff"] for e in held) + timedelta(minutes=2)
            hold_targets = Match.objects.filter(
                status="finished", start_timestamp__gte=start,
                start_timestamp__lte=stop,
            ).values("id","home_team_id","away_team_id",
                     "home_score","away_score","start_timestamp")
            hold_canonicals = [
                {"id":str(m["id"]), "home":str(m["home_team_id"]),
                 "away":str(m["away_team_id"]), "score":(m["home_score"],m["away_score"]),
                 "kickoff":m["start_timestamp"]}
                for m in hold_targets if m["home_score"] is not None
                and m["away_score"] is not None]
            verified = heldout_validation(held, hold_canonicals, ready)
        self.stdout.write("BSD GRAPH HOLDOUT: events=%d checked=%d passed=%d DB_WRITES=0" %
                          (len(held), len(verified), sum(v["passed"] for v in verified)))
        for item in verified[:15]:
            self.stdout.write("VALIDATION " + str(item))

