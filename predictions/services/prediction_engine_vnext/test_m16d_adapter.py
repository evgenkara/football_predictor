import unittest
from copy import deepcopy
from datetime import timedelta

from .m16d_adapter import adapt_m16d_candidate
from .test_api_football_adapter import NOW
from .test_snapshot_bridge import make_snapshot
from .snapshot_bridge import evaluate_snapshot
from .unified import build_profile


SHA = "a" * 64


class M16DAdapterTests(unittest.TestCase):

    def setUp(self):
        self.snapshot = make_snapshot()

        self.row = {
            "match_id": 42,
            "snapshot_id": 100,
            "kickoff": self.snapshot.kickoff.isoformat(),
            "m16d_freeze_sha256": SHA,
            "captured_at": self.snapshot.captured_at.isoformat(),
            "source_updated_at": (
                NOW - timedelta(minutes=12)
            ).isoformat(),
            "scoring_time": (
                NOW - timedelta(minutes=5)
            ).isoformat(),
            "candidate_created_at": (
                NOW - timedelta(minutes=3)
            ).isoformat(),
            "frozen_at": (
                NOW - timedelta(minutes=2)
            ).isoformat(),
            "m16d_over_25": 0.55,
            "m16d_under_25": 0.45,
        }

        self.kwargs = {
            "match_id": 42,
            "kickoff": self.snapshot.kickoff,
            "snapshot_id": 100,
            "snapshot_captured_at": self.snapshot.captured_at,
            "trusted_freeze_sha256": SHA,
            "as_of": NOW,
        }

    def adapt(self, row=None, **changes):
        args = {**self.kwargs, **changes}
        return adapt_m16d_candidate(
            row or self.row, **args
        )

    def test_valid_evidence(self):
        result = self.adapt()
        self.assertEqual(result.model_name, "M16D")
        self.assertEqual(result.market, "OU25")
        self.assertEqual(
            dict(result.probabilities)["OVER"], 0.55
        )

    def test_wrong_freeze(self):
        with self.assertRaises(ValueError):
            self.adapt(trusted_freeze_sha256="b" * 64)

    def test_wrong_snapshot(self):
        with self.assertRaises(ValueError):
            self.adapt(snapshot_id=999)

    def test_wrong_match(self):
        with self.assertRaises(ValueError):
            self.adapt(match_id=999)

    def test_kickoff_mismatch(self):
        with self.assertRaises(ValueError):
            self.adapt(
                kickoff=self.snapshot.kickoff
                + timedelta(minutes=15)
            )

    def test_late_candidate_rejected(self):
        row = deepcopy(self.row)
        row["candidate_created_at"] = (
            self.snapshot.kickoff
            + timedelta(seconds=1)
        ).isoformat()

        with self.assertRaises(ValueError):
            self.adapt(row)

    def test_future_source_update_rejected(self):
        row = deepcopy(self.row)
        row["source_updated_at"] = (
            NOW + timedelta(minutes=1)
        ).isoformat()

        with self.assertRaises(ValueError):
            self.adapt(row)

    def test_unified_profile(self):
        evidence = self.adapt()

        market = evaluate_snapshot(
            self.snapshot, as_of=NOW
        )

        profile = build_profile(
            match_id=42,
            kickoff=self.snapshot.kickoff,
            as_of=NOW,
            market_consensus=market["markets"],
            market_snapshot_id=100,
            market_captured_at=self.snapshot.captured_at,
            model_evidence=(evidence,),
        )

        ou = next(
            m for m in profile.markets
            if m.market == "OU25"
        )

        self.assertEqual(
            ou.status, "MARKET_AND_MODEL"
        )
        self.assertEqual(profile.decision, "NO_PICK")


if __name__ == "__main__":
    unittest.main()
