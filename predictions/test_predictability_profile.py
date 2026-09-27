from dataclasses import fields

from django.test import SimpleTestCase

from predictions.services.evidence_registry import (
    EvidencePermissions,
    ScientificStatus,
)

from predictions.services.predictability_profile import (
    AvailabilityState,
    DecisionDisposition,
    DecisionTrace,
    EvidenceState,
    MarketFamily,
    MarketState,
    ModelState,
    PredictabilityProfile,
    SignalDirection,
    SignalState,
)


class PredictabilityProfileTests(
    SimpleTestCase
):
    def profile(self):
        permissions = EvidencePermissions(
            research_analysis=True,
            prospective_shadow=True,
            selector_screening=True,
        )

        return PredictabilityProfile(
            match_id=1501932,
            market=MarketFamily.ONE_X_TWO,
            pick="H",
            decision_at=(
                "2026-09-27T10:00:00+00:00"
            ),

            model=ModelState(
                selected_probability=0.6671,
                confidence=0.6671,
                margin=0.21,
                decisiveness=0.42,
            ),

            market_state=MarketState(
                odds=1.53,
                implied_probability=0.65,
                bookmaker_count=8,
                snapshot_id=123,
                captured_at=(
                    "2026-09-27T09:55:00+00:00"
                ),
            ),

            signals=(
                SignalState(
                    name="structural_fragility",
                    availability=(
                        AvailabilityState.AVAILABLE
                    ),
                    value=-0.58767,
                    direction=(
                        SignalDirection.LOWER_IS_SAFER
                    ),
                    source_experiment="M16G",
                ),
            ),

            evidence=(
                EvidenceState(
                    experiment_id="M16G",
                    maturity=(
                        ScientificStatus.FROZEN_PROSPECTIVE
                    ),
                    availability=(
                        AvailabilityState.AVAILABLE
                    ),
                    permissions=permissions,
                    values={
                        "primary_fragility_score":
                            -0.58767,
                    },
                ),
            ),

            trace=DecisionTrace(
                disposition=(
                    DecisionDisposition.RESEARCH_ONLY
                ),
                reasons=(
                    "Profile contract smoke test.",
                ),
            ),
        )

    def test_profile_validates_and_serializes(
        self,
    ):
        profile = self.profile()

        profile.validate()

        payload = profile.to_dict()

        self.assertEqual(
            payload["market"],
            "1X2",
        )

        self.assertEqual(
            payload[
                "trace"
            ][
                "disposition"
            ],
            "RESEARCH_ONLY",
        )

    def test_profile_has_no_magic_aggregate_score(
        self,
    ):
        names = {
            item.name
            for item in fields(
                PredictabilityProfile
            )
        }

        self.assertNotIn(
            "predictability_score",
            names,
        )

        self.assertNotIn(
            "risk_score",
            names,
        )

    def test_invalid_probability_rejected(
        self,
    ):
        profile = self.profile()

        broken = PredictabilityProfile(
            match_id=profile.match_id,
            market=profile.market,
            pick=profile.pick,
            decision_at=profile.decision_at,

            model=ModelState(
                selected_probability=1.2,
                confidence=0.7,
            ),

            market_state=(
                profile.market_state
            ),
        )

        with self.assertRaises(
            ValueError
        ):
            broken.validate()

    def test_product_permissions_are_visible(
        self,
    ):
        profile = self.profile()

        permissions = (
            profile.product_permissions()
        )

        self.assertEqual(
            permissions,
            {
                "M16G": False,
            },
        )

    def test_duplicate_evidence_rejected(
        self,
    ):
        base = self.profile()

        duplicate = (
            base.evidence[
                0
            ],
            base.evidence[
                0
            ],
        )

        profile = PredictabilityProfile(
            match_id=base.match_id,
            market=base.market,
            pick=base.pick,
            decision_at=base.decision_at,
            model=base.model,
            market_state=base.market_state,
            signals=base.signals,
            evidence=duplicate,
        )

        with self.assertRaises(
            ValueError
        ):
            profile.validate()


class PredictabilityProfileV02FeatureFamilyTests(
    SimpleTestCase
):
    def test_directional_market_family_contract(
        self,
    ):
        from predictions.services.predictability_profile import (
            AvailabilityState,
            MarketSupportFeatureFamilyState,
        )

        family = MarketSupportFeatureFamilyState(
            availability=(
                AvailabilityState.AVAILABLE
            ),
            market_pick_probability=0.62,
            support_margin=0.18,
            support_rank=1,
            aligned=True,
            ha_separation=0.35,
            model_market_gap=0.08,
            source_experiment="M16G",
        )

        family.validate()

        payload = family.to_dict()

        self.assertEqual(
            payload[
                "support_rank"
            ],
            1,
        )

        self.assertTrue(
            payload[
                "aligned"
            ]
        )

    def test_alignment_contract_rejects_inconsistent_rank(
        self,
    ):
        from predictions.services.predictability_profile import (
            AvailabilityState,
            MarketSupportFeatureFamilyState,
        )

        family = MarketSupportFeatureFamilyState(
            availability=(
                AvailabilityState.AVAILABLE
            ),
            market_pick_probability=0.30,
            support_margin=-0.20,
            support_rank=3,
            aligned=True,
            ha_separation=0.40,
            model_market_gap=0.20,
        )

        with self.assertRaises(
            ValueError
        ):
            family.validate()


class PredictabilityProfileMarketProvenanceTests(
    SimpleTestCase
):
    def test_market_support_provenance_serializes(
        self,
    ):
        from predictions.services.predictability_profile import (
            AvailabilityState,
            MarketSupportFeatureFamilyState,
        )

        state = MarketSupportFeatureFamilyState(
            availability=(
                AvailabilityState.AVAILABLE
            ),
            market_pick_probability=0.60,
            support_margin=0.20,
            support_rank=1,
            aligned=True,
            ha_separation=0.40,
            model_market_gap=0.10,

            source_experiment="M16G",
            reference_frame="M16G_T24",

            observed_at=(
                "2026-09-26T09:40:14+00:00"
            ),

            source_updated_at=(
                "2026-09-26T08:15:31+00:00"
            ),

            decision_ready_at=(
                "2026-09-26T09:40:14+00:00"
            ),

            candidate_recorded_at=(
                "2026-09-26T09:42:33+00:00"
            ),
        )

        state.validate()

        payload = state.to_dict()

        self.assertEqual(
            payload[
                "reference_frame"
            ],
            "M16G_T24",
        )

        self.assertEqual(
            payload[
                "observed_at"
            ],
            "2026-09-26T09:40:14+00:00",
        )

        self.assertEqual(
            payload[
                "source_updated_at"
            ],
            "2026-09-26T08:15:31+00:00",
        )

        self.assertEqual(
            payload[
                "decision_ready_at"
            ],
            "2026-09-26T09:40:14+00:00",
        )

        self.assertEqual(
            payload[
                "candidate_recorded_at"
            ],
            "2026-09-26T09:42:33+00:00",
        )
