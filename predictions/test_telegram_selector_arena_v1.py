from django.test import SimpleTestCase

from predictions.services.telegram_selector_arena_v1 import (
    linear_quantile,
    longest_losing_streak,
    policy_flags,
    wilson_interval,
)


class TelegramSelectorArenaV1Tests(
    SimpleTestCase
):
    def test_linear_quantile(self):
        values = [
            -0.6,
            -0.5,
            -0.4,
            -0.3,
            -0.2,
        ]

        self.assertAlmostEqual(
            linear_quantile(
                values,
                0.50,
            ),
            -0.4,
        )

    def test_policy_nesting(self):
        cutpoints = {
            "safe50": -0.30,
            "safe25": -0.45,
            "safe10": -0.55,
        }

        safest = policy_flags(
            confidence=0.80,
            risk=-0.60,
            cutpoints=cutpoints,
        )

        self.assertTrue(
            safest[
                "S2_M16G_SAFE50"
            ]
        )
        self.assertTrue(
            safest[
                "S3_M16G_SAFE25"
            ]
        )
        self.assertTrue(
            safest[
                "S4_M16G_SAFE10"
            ]
        )

        middle = policy_flags(
            confidence=0.70,
            risk=-0.40,
            cutpoints=cutpoints,
        )

        self.assertTrue(
            middle[
                "S2_M16G_SAFE50"
            ]
        )
        self.assertFalse(
            middle[
                "S3_M16G_SAFE25"
            ]
        )
        self.assertFalse(
            middle[
                "S4_M16G_SAFE10"
            ]
        )

    def test_hc_threshold(self):
        flags = policy_flags(
            confidence=0.745,
            risk=0.0,
            cutpoints={
                "safe50": -0.1,
                "safe25": -0.2,
                "safe10": -0.3,
            },
        )

        self.assertTrue(
            flags[
                "S1_HC_0745"
            ]
        )

    def test_wilson(self):
        low, high = wilson_interval(
            10,
            10,
        )

        self.assertGreater(
            low,
            0.70,
        )
        self.assertAlmostEqual(
            high,
            1.0,
            places=12,
        )

    def test_losing_streak(self):
        rows = [
            {"correct": True},
            {"correct": False},
            {"correct": False},
            {"correct": True},
            {"correct": False},
        ]

        self.assertEqual(
            longest_losing_streak(
                rows
            ),
            2,
        )
