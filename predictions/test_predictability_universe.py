from django.test import SimpleTestCase

from predictions.services.predictability_universe import (
    PredictabilityUniverseRow,
    describe,
    linear_quantile,
    reciprocal_no_vig,
    summarize_universe,
)


class PredictabilityUniverseTests(
    SimpleTestCase
):
    def row(
        self,
        *,
        snapshot_id,
        confidence=0.70,
        m16g=True,
        m16l=False,
        gap=0.10,
    ):
        return PredictabilityUniverseRow(
            snapshot_id=snapshot_id,
            match_id=1000 + snapshot_id,

            kickoff=(
                "2026-09-27T12:00:00+00:00"
            ),

            local_match_day="2026-09-27",

            pick="H",

            selected_probability=0.70,
            confidence=confidence,
            model_margin=0.30,

            odds=1.80,

            raw_implied_probability=(
                1.0 / 1.80
            ),

            market_no_vig_probability=(
                0.60
            ),

            model_market_gap_raw=(
                0.70
                - 1.0 / 1.80
            ),

            model_market_gap_no_vig=(
                gap
            ),

            abs_model_market_gap_no_vig=(
                abs(gap)
            ),

            bookmaker_count=8,

            m16g_available=m16g,
            m16g_fragility=(
                -0.40
                if m16g
                else None
            ),
            m16g_maturity=(
                "FROZEN_PROSPECTIVE"
            ),
            m16g_screening_permission=True,
            m16g_product_permission=False,

            m16l_available=m16l,
            m16l_adverse_move=(
                0.02
                if m16l
                else None
            ),
            m16l_maturity=(
                "FROZEN_PROSPECTIVE"
            ),
            m16l_product_permission=False,

            freshness_ok=True,
            market_depth_ok=True,
            integrity_ok=True,

            disposition="RESEARCH_ONLY",
        )

    def test_no_vig_probability(
        self,
    ):
        value = reciprocal_no_vig(
            {
                "H": 2.0,
                "D": 4.0,
                "A": 4.0,
            },
            "H",
        )

        self.assertAlmostEqual(
            value,
            0.5,
        )

    def test_no_vig_requires_complete_market(
        self,
    ):
        value = reciprocal_no_vig(
            {
                "H": 2.0,
                "D": 4.0,
            },
            "H",
        )

        self.assertIsNone(
            value
        )

    def test_linear_quantile(
        self,
    ):
        values = [
            1.0,
            2.0,
            3.0,
            4.0,
            5.0,
        ]

        self.assertEqual(
            linear_quantile(
                values,
                0.50,
            ),
            3.0,
        )

    def test_describe(
        self,
    ):
        result = describe(
            [
                1.0,
                2.0,
                3.0,
            ]
        )

        self.assertEqual(
            result[
                "n"
            ],
            3,
        )

        self.assertEqual(
            result[
                "median"
            ],
            2.0,
        )

    def test_summary_evidence_matrix(
        self,
    ):
        rows = [
            self.row(
                snapshot_id=1,
                m16g=True,
                m16l=False,
            ),

            self.row(
                snapshot_id=2,
                m16g=True,
                m16l=True,
                confidence=0.80,
            ),

            self.row(
                snapshot_id=3,
                m16g=False,
                m16l=False,
            ),
        ]

        metadata = {
            "schema_version":
                "predictability_universe_v0.1",

            "decision_at":
                "2026-09-27T10:00:00+00:00",

            "model_version":
                "test",

            "telegram_min_confidence":
                0.60,

            "telegram_min_odds":
                1.40,

            "confidence_candidates":
                3,

            "market_rejected":
                0,

            "qualified":
                3,

            "outcomes_read":
                False,

            "settlements_read":
                False,

            "product_policy_changed":
                False,
        }

        summary = summarize_universe(
            rows,
            metadata,
        )

        self.assertEqual(
            summary[
                "coverage"
            ][
                "M16G"
            ],
            2,
        )

        self.assertEqual(
            summary[
                "coverage"
            ][
                "M16L"
            ],
            1,
        )

        self.assertEqual(
            summary[
                "coverage"
            ][
                "BOTH"
            ],
            1,
        )

        self.assertEqual(
            summary[
                "counts"
            ][
                "hc_0745"
            ],
            1,
        )

        self.assertEqual(
            summary[
                "counts"
            ][
                "product_permission_rows"
            ],
            0,
        )


class PredictabilityUniverseV02FeatureFamilyTests(
    SimpleTestCase
):
    def test_summary_tracks_directionality(
        self,
    ):
        base = PredictabilityUniverseTests()

        aligned = base.row(
            snapshot_id=101,
            m16g=True,
        )

        opposed = base.row(
            snapshot_id=102,
            m16g=True,
        )

        aligned = PredictabilityUniverseRow(
            **{
                **aligned.to_dict(),
                "market_support_margin": 0.20,
                "market_support_rank": 1,
                "market_aligned": True,
                "market_ha_separation": 0.40,
                "evidence_market_pick_probability": 0.60,
                "evidence_model_market_gap": 0.10,
            }
        )

        opposed = PredictabilityUniverseRow(
            **{
                **opposed.to_dict(),
                "market_support_margin": -0.30,
                "market_support_rank": 3,
                "market_aligned": False,
                "market_ha_separation": 0.50,
                "evidence_market_pick_probability": 0.20,
                "evidence_model_market_gap": 0.50,
            }
        )

        metadata = {
            "schema_version":
                "predictability_universe_v0.1",

            "decision_at":
                "2026-09-27T10:00:00+00:00",

            "model_version":
                "test",

            "telegram_min_confidence":
                0.60,

            "telegram_min_odds":
                1.40,

            "confidence_candidates":
                2,

            "market_rejected":
                0,

            "qualified":
                2,

            "outcomes_read":
                False,

            "settlements_read":
                False,

            "product_policy_changed":
                False,
        }

        summary = summarize_universe(
            [
                aligned,
                opposed,
            ],
            metadata,
        )

        self.assertEqual(
            summary[
                "counts"
            ][
                "market_aligned"
            ],
            1,
        )

        self.assertEqual(
            summary[
                "counts"
            ][
                "market_opposed"
            ],
            1,
        )

        self.assertEqual(
            summary[
                "market_support_rank"
            ],
            {
                "1": 1,
                "3": 1,
            },
        )
