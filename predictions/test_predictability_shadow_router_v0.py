from django.test import SimpleTestCase

from predictions.services.predictability_shadow_router_v0 import (
    POLICIES,
    derive_first_selections,
    policy_flags,
    wilson_interval,
)


class PredictabilityShadowRouterV0Tests(
    SimpleTestCase
):
    def test_policy_contract(
        self,
    ):
        flags = policy_flags(
            confidence=0.80,
            historical_rank=1,
            current_rank=1,
        )

        self.assertEqual(
            set(
                flags
            ),
            set(
                POLICIES
            ),
        )

        self.assertTrue(
            all(
                flags.values()
            )
        )

    def test_current_alignment_can_arrive_later(
        self,
    ):
        first = policy_flags(
            confidence=0.70,
            historical_rank=1,
            current_rank=2,
        )

        second = policy_flags(
            confidence=0.70,
            historical_rank=1,
            current_rank=1,
        )

        self.assertTrue(
            first[
                "R0_CURRENT"
            ]
        )

        self.assertFalse(
            first[
                "R1_CURRENT_ALIGNED"
            ]
        )

        self.assertTrue(
            second[
                "R1_CURRENT_ALIGNED"
            ]
        )

        self.assertTrue(
            second[
                "R2_PERSISTENT_ALIGNED"
            ]
        )

    def test_hc_does_not_override_market_opposition(
        self,
    ):
        flags = policy_flags(
            confidence=0.90,
            historical_rank=1,
            current_rank=2,
        )

        self.assertFalse(
            flags[
                "R3_HC_CURRENT_ALIGNED"
            ]
        )

        self.assertFalse(
            flags[
                "R4_HC_PERSISTENT_ALIGNED"
            ]
        )

    def test_missing_historical_state_only_blocks_persistent_policies(
        self,
    ):
        flags = policy_flags(
            confidence=0.80,
            historical_rank=None,
            current_rank=1,
        )

        self.assertTrue(
            flags[
                "R0_CURRENT"
            ]
        )

        self.assertTrue(
            flags[
                "R1_CURRENT_ALIGNED"
            ]
        )

        self.assertFalse(
            flags[
                "R2_PERSISTENT_ALIGNED"
            ]
        )

        self.assertTrue(
            flags[
                "R3_HC_CURRENT_ALIGNED"
            ]
        )

        self.assertFalse(
            flags[
                "R4_HC_PERSISTENT_ALIGNED"
            ]
        )

    def test_first_qualifying_evaluation_is_selected(
        self,
    ):
        freeze = {
            "sha256": "router-freeze",
        }

        def event(
            *,
            evaluation_id,
            evaluated_at,
            current_rank,
        ):
            flags = policy_flags(
                confidence=0.70,
                historical_rank=1,
                current_rank=current_rank,
            )

            return {
                "freeze_sha256":
                    "router-freeze",

                "evaluation_id":
                    evaluation_id,

                "evaluated_at":
                    evaluated_at,

                "snapshot_id":
                    10,

                "match_id":
                    100,

                "pick":
                    "H",

                "kickoff":
                    "2026-09-27T15:00:00+00:00",

                "local_match_day":
                    "2026-09-27",

                "confidence":
                    0.70,

                "current_market": {
                    "selected_odds":
                        1.80,

                    "odds_snapshot_id":
                        int(
                            evaluation_id.split(
                                ":"
                            )[1]
                        ),

                    "captured_at":
                        evaluated_at,

                    "support_rank":
                        current_rank,

                    "aligned":
                        current_rank
                        == 1,

                    "support_margin":
                        (
                            0.10
                            if current_rank
                            == 1
                            else -0.10
                        ),
                },

                "m16g_t24": {
                    "available":
                        True,

                    "support_rank":
                        1,

                    "aligned":
                        True,

                    "support_margin":
                        0.20,

                    "observed_at":
                        "2026-09-26T15:00:00+00:00",
                },

                "m16l": {
                    "available":
                        False,
                },

                "policy_eligible":
                    flags,
            }

        events = [
            event(
                evaluation_id="10:1",
                evaluated_at=(
                    "2026-09-27T10:00:00+00:00"
                ),
                current_rank=2,
            ),
            event(
                evaluation_id="10:2",
                evaluated_at=(
                    "2026-09-27T11:00:00+00:00"
                ),
                current_rank=1,
            ),
        ]

        selections = derive_first_selections(
            events=events,
            freeze=freeze,
        )

        by_policy = {
            row[
                "policy"
            ]: row
            for row in selections
        }

        self.assertEqual(
            by_policy[
                "R0_CURRENT"
            ][
                "first_qualifying_evaluation_id"
            ],
            "10:1",
        )

        self.assertEqual(
            by_policy[
                "R1_CURRENT_ALIGNED"
            ][
                "first_qualifying_evaluation_id"
            ],
            "10:2",
        )

        self.assertEqual(
            by_policy[
                "R2_PERSISTENT_ALIGNED"
            ][
                "first_qualifying_evaluation_id"
            ],
            "10:2",
        )

    def test_wilson_is_float_safe(
        self,
    ):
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
