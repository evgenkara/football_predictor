from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase
from django.utils import timezone

from predictions.services import (
    official_picks_v2 as service,
)


class OfficialPickV2EvaluationTests(
    SimpleTestCase
):

    def make_snapshot(
        self,
        confidence,
        *,
        high_confidence=False,
        now=None,
    ):
        now = now or timezone.now()

        generated = (
            now
            - timedelta(hours=6)
        )

        kickoff = (
            now
            + timedelta(hours=3)
        )

        return SimpleNamespace(
            pk=100,
            match_id=200,

            snapshot_label="PROSPECTIVE",

            generated_at=generated,
            data_cutoff=generated,

            kickoff=kickoff,

            predicted_outcome="H",

            p_home=confidence,
            p_draw=(
                (1.0 - confidence)
                / 2.0
            ),
            p_away=(
                (1.0 - confidence)
                / 2.0
            ),

            confidence=confidence,

            high_confidence=(
                high_confidence
            ),
        )

    def make_odds(
        self,
        captured_at,
    ):
        return SimpleNamespace(
            pk=300,
            captured_at=captured_at,
        )

    def consensus(self):
        return {
            "bookmaker_count": 5,

            "odds": {
                "H": 1.60,
                "D": 3.60,
                "A": 5.00,
            },

            "fair_probability": {
                "H": 0.60,
                "D": 0.25,
                "A": 0.15,
            },
        }

    def evaluate(
        self,
        snapshot,
        odds,
        *,
        now,
    ):
        with (
            patch.object(
                service,
                "latest_pre_selection_odds",
                return_value=odds,
            ),
            patch.object(
                service,
                "extract_match_winner_consensus",
                return_value=self.consensus(),
            ),
        ):
            return service.evaluate_snapshot(
                snapshot,
                now=now,
            )

    def test_0649_is_rejected(self):
        now = timezone.now()
        snapshot = self.make_snapshot(0.649, now=now)
        odds = self.make_odds(now - timedelta(minutes=5))

        result = self.evaluate(snapshot, odds, now=now)

        self.assertFalse(result["eligible"])
        self.assertEqual(result["reason"], "confidence_below_min")

    def test_0650_is_solid_signal(self):
        now = timezone.now()
        snapshot = self.make_snapshot(0.650, now=now)
        odds = self.make_odds(now - timedelta(minutes=5))

        result = self.evaluate(snapshot, odds, now=now)

        self.assertTrue(result["eligible"])
        self.assertEqual(result["signal_tier"], service.SIGNAL_SOLID)

    def test_0699_remains_solid_signal(self):
        now = timezone.now()
        snapshot = self.make_snapshot(0.699, now=now)
        odds = self.make_odds(now - timedelta(minutes=5))

        result = self.evaluate(snapshot, odds, now=now)

        self.assertTrue(result["eligible"])
        self.assertEqual(result["signal_tier"], service.SIGNAL_SOLID)

    def test_0700_is_strong_signal(self):
        now = timezone.now()

        snapshot = self.make_snapshot(
            0.700,
            high_confidence=False,
            now=now,
        )

        odds = self.make_odds(
            now - timedelta(minutes=5)
        )

        result = self.evaluate(
            snapshot,
            odds,
            now=now,
        )

        self.assertTrue(
            result["eligible"]
        )

        self.assertEqual(
            result["signal_tier"],
            service.SIGNAL_STRONG,
        )

    def test_0745_is_high_confidence(self):
        now = timezone.now()

        snapshot = self.make_snapshot(
            0.745,
            high_confidence=True,
            now=now,
        )

        odds = self.make_odds(
            now - timedelta(minutes=5)
        )

        result = self.evaluate(
            snapshot,
            odds,
            now=now,
        )

        self.assertTrue(
            result["eligible"]
        )

        self.assertEqual(
            result["signal_tier"],
            service.SIGNAL_HIGH_CONFIDENCE,
        )

    def test_late_odds_are_allowed(self):
        now = timezone.now()

        snapshot = self.make_snapshot(
            0.720,
            high_confidence=False,
            now=now,
        )

        # Odds arrived AFTER prediction generation,
        # but BEFORE selection and kickoff.
        odds = self.make_odds(
            snapshot.generated_at
            + timedelta(hours=4)
        )

        result = self.evaluate(
            snapshot,
            odds,
            now=now,
        )

        self.assertTrue(
            result["eligible"]
        )

        self.assertTrue(
            result[
                "odds_captured_after_prediction"
            ]
        )

    def test_missing_odds_waits(self):
        now = timezone.now()

        snapshot = self.make_snapshot(
            0.720,
            now=now,
        )

        with patch.object(
            service,
            "latest_pre_selection_odds",
            return_value=None,
        ):
            result = (
                service.evaluate_snapshot(
                    snapshot,
                    now=now,
                )
            )

        self.assertFalse(
            result["eligible"]
        )

        self.assertEqual(
            result["reason"],
            "waiting_for_odds",
        )
