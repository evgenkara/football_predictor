"""Pure fixture graph tests; no provider HTTP or writes."""
from datetime import datetime, timedelta, timezone
from django.test import SimpleTestCase
from provider_data.management.commands.bsd_fixture_graph_shadow import graph_proposals

T = datetime(2026, 10, 1, tzinfo=timezone.utc)


def fixture(i, h, a, *, bsd=True, score=(2, 1), minute=0):
    return {"id": ("b" if bsd else "a")+str(i), "home": h, "away": a,
            "kickoff": T + timedelta(days=i, minutes=minute),
            "score": score, "status": "finished"}


class BsdGraphTests(SimpleTestCase):
    def test_three_opponents_confirm_candidate_only(self):
        events = [fixture(i, "B1", "B"+str(i+1)) for i in (1,2,3)]
        targets = [fixture(i, "A1", "A"+str(i+1), bsd=False) for i in (1,2,3)]
        result = graph_proposals(events, targets)
        self.assertEqual(result["unique_fixture_candidates"], 3)
        self.assertEqual(len(result["club_candidates"]), 1)
        self.assertEqual(result["club_candidates"][0]["bsd_team_id"], "B1")

    def test_single_fixture_not_proof(self):
        result = graph_proposals([fixture(1,"B1","B2")],
                                 [fixture(1,"A1","A2",bsd=False)])
        self.assertEqual(result["club_candidates"], [])

    def test_duplicate_score_kickoff_ambiguous(self):
        e = [fixture(i,"B1","B"+str(i+1)) for i in (1,2,3)]
        t = [fixture(i,"A1","A"+str(i+1),bsd=False) for i in (1,2,3)]
        t.append(fixture(2,"AX","AY",bsd=False))
        result = graph_proposals(e,t)
        self.assertEqual(result["club_candidates"], [])

    def test_conflicting_target_rejected(self):
        e = [fixture(i,"B1","B"+str(i+1)) for i in (1,2,3,4)]
        t = [fixture(i,"A1","A"+str(i+1),bsd=False) for i in (1,2,3)]
        t.append(fixture(4,"AX","A5",bsd=False))
        self.assertEqual(graph_proposals(e,t)["club_candidates"], [])
