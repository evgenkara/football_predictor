from django.test import SimpleTestCase
from django.core.management.base import CommandError
from provider_data.management.commands.verify_bsd_tournament_graph import propose, fingerprint


class FullTournamentEvidenceTests(SimpleTestCase):
    def test_three_preverified_distinct_opponents(self):
        edges = [("unknown","known"+str(i),"123","api"+str(i),"m"+str(i))
                 for i in range(3)]
        anchors = {"known"+str(i):"api"+str(i) for i in range(3)}
        found, reasons = propose(edges, anchors)
        self.assertEqual([(x["bsd_team_id"], x["canonical_team_id"]) for x in found],
                         [("unknown",123)])

    def test_nonmatching_anchor_fails_closed(self):
        with self.assertRaises(CommandError):
            propose([("unknown","known","123","apiOther","m1")],
                    {"known":"apiGood"})

    def test_no_witness_is_no_promotion(self):
        edges = [("unknown","other"+str(i),"123","api"+str(i),"m"+str(i))
                 for i in range(5)]
        found, reasons = propose(edges, {})
        self.assertEqual(found, [])
        self.assertGreaterEqual(reasons["insufficient_independent_opponents"], 1)

    def test_fingerprint_tracks_evidence_change(self):
        a = [{"bsd_team_id":"1","canonical_team_id":2,"source_pk":10,
              "fixture_ids":["a","b","c"],"witnesses":["x","y","z"]}]
        b = [dict(a[0], witnesses=["x","y","other"])]
        self.assertNotEqual(fingerprint(a),fingerprint(b))
