import unittest
from dataclasses import replace
from datetime import timedelta

from .test_api_football_adapter import NOW
from .test_snapshot_bridge import make_snapshot
from .snapshot_bridge import evaluate_snapshot
from .unified import build_profile, ModelEvidence


class UnifiedTests(unittest.TestCase):

    def setUp(self):
        self.snapshot = make_snapshot()
        self.result = evaluate_snapshot(
            self.snapshot,
            as_of=NOW,
        )

        self.args = dict(
            match_id=42,
            kickoff=self.snapshot.kickoff,
            as_of=NOW,
            market_consensus=self.result["markets"],
            market_snapshot_id=self.snapshot.id,
            market_captured_at=self.snapshot.captured_at,
        )

        self.model = ModelEvidence(
            match_id=42,
            kickoff=self.snapshot.kickoff,
            market="OU25",
            model_name="M16D",
            freeze_sha256="a" * 64,
            source_snapshot_id="snapshot-1",
            input_available_at=NOW - timedelta(hours=2),
            scored_at=NOW - timedelta(hours=1),
            published_at=NOW - timedelta(minutes=30),
            probabilities=(
                ("OVER", 0.55),
                ("UNDER", 0.45),
            ),
        )

    def test_market_only(self):
        profile = build_profile(**self.args)
        self.assertEqual(profile.decision, "NO_PICK")
        self.assertEqual(
            [v.status for v in profile.markets],
            ["MARKET_ONLY"] * 3,
        )

    def test_market_and_model(self):
        profile = build_profile(
            **self.args,
            model_evidence=[self.model],
        )
        status = {
            v.market: v.status for v in profile.markets
        }
        self.assertEqual(
            status["OU25"], "MARKET_AND_MODEL"
        )
        self.assertEqual(profile.decision, "NO_PICK")

    def test_future_model_rejected(self):
        bad = replace(
            self.model,
            published_at=NOW + timedelta(seconds=1),
        )
        with self.assertRaises(ValueError):
            build_profile(
                **self.args, model_evidence=[bad]
            )

    def test_future_inputs_rejected(self):
        bad = replace(
            self.model,
            input_available_at=NOW,
        )
        with self.assertRaises(ValueError):
            build_profile(
                **self.args, model_evidence=[bad]
            )

    def test_wrong_match_rejected(self):
        bad = replace(self.model, match_id=99)
        with self.assertRaises(ValueError):
            build_profile(
                **self.args, model_evidence=[bad]
            )

    def test_wrong_kickoff_rejected(self):
        bad = replace(
            self.model,
            kickoff=self.model.kickoff + timedelta(hours=1),
        )
        with self.assertRaises(ValueError):
            build_profile(
                **self.args, model_evidence=[bad]
            )

    def test_invalid_probability_rejected(self):
        bad = replace(
            self.model,
            probabilities=(
                ("OVER", 0.8),
                ("UNDER", 0.5),
            ),
        )
        with self.assertRaises(ValueError):
            build_profile(
                **self.args, model_evidence=[bad]
            )

    def test_duplicate_model_rejected(self):
        with self.assertRaises(ValueError):
            build_profile(
                **self.args,
                model_evidence=[self.model, self.model],
            )

    def test_future_market_rejected(self):
        args = dict(self.args)
        args["market_captured_at"] = NOW + timedelta(seconds=1)

        with self.assertRaises(ValueError):
            build_profile(**args)

    def test_after_kickoff_rejected(self):
        args = dict(self.args)
        args["as_of"] = self.snapshot.kickoff

        with self.assertRaises(ValueError):
            build_profile(**args)
