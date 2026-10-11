import unittest
from datetime import timedelta

from .test_api_football_adapter import NOW
from .test_snapshot_bridge import make_snapshot
from .snapshot_bridge import evaluate_snapshot
from .unified import build_profile, ModelEvidence
from .router_features import extract_ou25_features


class RouterFeatureTests(unittest.TestCase):

    def make_profile(self, with_model=True):
        snap = make_snapshot()
        market = evaluate_snapshot(snap, as_of=NOW)

        evidence = ModelEvidence(
            match_id=42,
            kickoff=snap.kickoff,
            market="OU25",
            model_name="M16D",
            freeze_sha256="a" * 64,
            source_snapshot_id="100",
            input_available_at=NOW - timedelta(hours=2),
            scored_at=NOW - timedelta(hours=1),
            published_at=NOW - timedelta(minutes=30),
            probabilities=(
                ("OVER", 0.65),
                ("UNDER", 0.35),
            ),
        )

        return build_profile(
            match_id=42,
            kickoff=snap.kickoff,
            as_of=NOW,
            market_consensus=market["markets"],
            market_snapshot_id=100,
            market_captured_at=snap.captured_at,
            model_evidence=(evidence,) if with_model else (),
        )

    def test_features(self):
        profile = self.make_profile()
        f = extract_ou25_features(profile)

        self.assertEqual(f.match_id, 42)
        self.assertEqual(f.model_name, "M16D")
        self.assertEqual(f.model_over, 0.65)
        self.assertGreaterEqual(f.disagreement, 0)
        self.assertGreaterEqual(f.bookmaker_count, 2)
        self.assertGreater(f.hours_to_kickoff, 0)

    def test_missing_model_returns_none(self):
        profile = self.make_profile(False)
        self.assertIsNone(
            extract_ou25_features(profile)
        )

    def test_no_pick_unchanged(self):
        profile = self.make_profile()
        extract_ou25_features(profile)
        self.assertEqual(profile.decision, "NO_PICK")
