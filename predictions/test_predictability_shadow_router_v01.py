from django.test import SimpleTestCase

from predictions.services.predictability_shadow_router_v01 import (
    POLICIES,
    derive_first_selections,
    policy_flags,
    wilson_interval,
)


class PredictabilityShadowRouterV01Tests(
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


class PredictabilityShadowRouterV01StateIdentityTests(
    SimpleTestCase
):
    def market_support(
        self,
        *,
        available,
    ):
        from types import SimpleNamespace

        if not available:
            return SimpleNamespace(
                availability=SimpleNamespace(
                    value="MISSING"
                ),

                reference_frame=None,
                observed_at=None,
                decision_ready_at=None,
                market_pick_probability=None,
                support_margin=None,
                support_rank=None,
                aligned=None,
                ha_separation=None,
            )

        return SimpleNamespace(
            availability=SimpleNamespace(
                value="AVAILABLE"
            ),

            reference_frame="M16G_T24",

            observed_at=(
                "2026-09-27T00:00:00+00:00"
            ),

            decision_ready_at=(
                "2026-09-27T00:00:00+00:00"
            ),

            market_pick_probability=0.60,
            support_margin=0.20,
            support_rank=1,
            aligned=True,
            ha_separation=0.40,
        )

    def current_market(self):
        return {
            "odds_snapshot_id": 123,

            "captured_at":
                "2026-09-27T06:00:00+00:00",

            "selected_odds":
                1.70,

            "selected_no_vig_probability":
                0.60,

            "support_margin":
                0.20,

            "support_rank":
                1,

            "aligned":
                True,

            "ha_separation":
                0.40,

            "probabilities": {
                "H": 0.60,
                "D": 0.20,
                "A": 0.20,
            },
        }

    def test_identity_is_stable_when_state_is_unchanged(
        self,
    ):
        from predictions.services.predictability_shadow_router_v01 import (
            evaluation_state_identity,
        )

        market = self.current_market()

        evidence = self.market_support(
            available=True
        )

        first = evaluation_state_identity(
            snapshot_id=10,
            current_market=market,
            market_support=evidence,
        )

        second = evaluation_state_identity(
            snapshot_id=10,
            current_market=market,
            market_support=evidence,
        )

        self.assertEqual(
            first,
            second,
        )

    def test_m16g_arrival_changes_identity_with_same_odds_snapshot(
        self,
    ):
        from predictions.services.predictability_shadow_router_v01 import (
            evaluation_state_identity,
        )

        market = self.current_market()

        before = evaluation_state_identity(
            snapshot_id=10,
            current_market=market,
            market_support=self.market_support(
                available=False
            ),
        )

        after = evaluation_state_identity(
            snapshot_id=10,
            current_market=market,
            market_support=self.market_support(
                available=True
            ),
        )

        self.assertNotEqual(
            before,
            after,
        )

    def test_current_market_change_changes_identity(
        self,
    ):
        from predictions.services.predictability_shadow_router_v01 import (
            evaluation_state_identity,
        )

        first_market = self.current_market()

        second_market = dict(
            first_market
        )

        second_market[
            "selected_odds"
        ] = 1.75

        evidence = self.market_support(
            available=True
        )

        first = evaluation_state_identity(
            snapshot_id=10,
            current_market=first_market,
            market_support=evidence,
        )

        second = evaluation_state_identity(
            snapshot_id=10,
            current_market=second_market,
            market_support=evidence,
        )

        self.assertNotEqual(
            first,
            second,
        )
