from django.test import SimpleTestCase

from predictions.services.full_model_audit_performance_typed import (
    TYPED_READY,
)

from predictions.services.full_model_audit_performance_typed_tranche_c import (
    adapt_m11,
    adapt_m18,
    adapt_m19,
    adapt_v092,
    extract_express_section,
    parse_express_section,
)


class FullModelAuditTypedPerformanceTrancheCTests(
    SimpleTestCase
):
    def test_real_express_section_parser_shape(
        self,
    ):
        output = """
MSX060 | express_1x2_shadow_060_v1
==============================================================================================================
total: 122 | pending: 7 | settled: 115 | void: 0 | invalid: 0
wins: 33 | losses: 82
hit rate: 28.70%
avg settled odds: 3.496
profit: -0.34u
ROI: -0.29%
max drawdown: 16.74u
longest losing streak: 15
avg odds all frozen picks: 3.468

MSX065 | express_1x2_shadow_065_v1
"""

        section = extract_express_section(
            output,
            "MSX060",
            "express_1x2_shadow_060_v1",
        )

        self.assertIsNotNone(
            section
        )

        metrics = parse_express_section(
            section
        )

        self.assertEqual(
            metrics[
                "settled_n"
            ],
            115,
        )

        self.assertEqual(
            metrics[
                "wins"
            ],
            33,
        )

        self.assertAlmostEqual(
            metrics[
                "parlay_hit_rate"
            ],
            0.287,
        )

        self.assertAlmostEqual(
            metrics[
                "average_combined_odds"
            ],
            3.496,
        )

        self.assertAlmostEqual(
            metrics[
                "flat_stake_roi"
            ],
            -0.0029,
        )

    def test_m11_time_validation(
        self,
    ):
        result = adapt_m11()

        self.assertEqual(
            result[
                "state"
            ],
            TYPED_READY,
        )

        self.assertIn(
            "M11_DYNAMIC",
            result[
                "metrics"
            ][
                "probability_quality"
            ],
        )

        self.assertIn(
            "MARKET",
            result[
                "metrics"
            ][
                "probability_quality"
            ],
        )

        self.assertFalse(
            result[
                "metrics"
            ][
                "new_router_threshold_fitted"
            ]
        )

    def test_m18_historical_audit(
        self,
    ):
        result = adapt_m18()

        self.assertEqual(
            result[
                "state"
            ],
            TYPED_READY,
        )

        self.assertGreater(
            result[
                "metrics"
            ][
                "evaluated_candidate_rows"
            ],
            0,
        )

        self.assertTrue(
            result[
                "evidence"
            ][
                "report_is_authoritative"
            ]
        )

    def test_m19_historical_audit(
        self,
    ):
        result = adapt_m19()

        self.assertEqual(
            result[
                "state"
            ],
            TYPED_READY,
        )

        self.assertGreater(
            result[
                "metrics"
            ][
                "evaluated_candidate_rows"
            ],
            0,
        )

        self.assertGreater(
            result[
                "metrics"
            ][
                "market_benchmark_rows"
            ],
            0,
        )

    def test_v092_uses_existing_benchmark(
        self,
    ):
        result = adapt_v092()

        self.assertEqual(
            result[
                "state"
            ],
            TYPED_READY,
        )

        self.assertEqual(
            result[
                "metrics"
            ][
                "candidate_id"
            ],
            "V092-B",
        )

        self.assertTrue(
            result[
                "metrics"
            ][
                "benchmark_only"
            ]
        )

        self.assertFalse(
            result[
                "metrics"
            ][
                "prospective_product_evidence"
            ]
        )

        self.assertFalse(
            result[
                "evidence"
            ][
                "benchmark_rerun"
            ]
        )
