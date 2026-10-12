from django.test import SimpleTestCase

from predictions.services.full_model_audit_performance_typed import (
    NON_PREDICTIVE_READY,
    TYPED_READY,
    adapt_m13,
    adapt_m14,
    adapt_m15,
    adapt_m16d,
    adapt_m17c,
    adapt_m17d,
    binary_probability_metrics,
    load_role_contract,
    roc_auc,
)


class FullModelAuditTypedPerformanceTests(
    SimpleTestCase
):
    def test_role_contract_has_52_units(
        self,
    ):
        payload = load_role_contract()

        self.assertEqual(
            len(
                payload[
                    "hardened_analysis_units"
                ]
            ),
            52,
        )

    def test_binary_probability_metrics(
        self,
    ):
        result = (
            binary_probability_metrics([
                (
                    0.8,
                    True,
                ),
                (
                    0.2,
                    False,
                ),
            ])
        )

        self.assertEqual(
            result[
                "n"
            ],
            2,
        )

        self.assertAlmostEqual(
            result[
                "accuracy_at_05"
            ],
            1.0,
        )

        self.assertAlmostEqual(
            result[
                "brier"
            ],
            0.04,
        )

    def test_auc_perfect_order(
        self,
    ):
        value = roc_auc(
            [
                0.1,
                0.2,
                0.8,
                0.9,
            ],
            [
                False,
                False,
                True,
                True,
            ],
        )

        self.assertAlmostEqual(
            value,
            1.0,
        )

    def test_m13_adapter(
        self,
    ):
        result = adapt_m13()

        self.assertEqual(
            result[
                "state"
            ],
            TYPED_READY,
        )

        self.assertTrue(
            result[
                "metrics"
            ]
        )

    def test_m14_adapter(
        self,
    ):
        result = adapt_m14()

        self.assertEqual(
            result[
                "state"
            ],
            TYPED_READY,
        )

    def test_m15_adapter(
        self,
    ):
        result = adapt_m15()

        self.assertEqual(
            result[
                "state"
            ],
            TYPED_READY,
        )

    def test_m16d_adapter(
        self,
    ):
        result = adapt_m16d()

        self.assertEqual(
            result[
                "state"
            ],
            TYPED_READY,
        )

        self.assertIn(
            "M16D",
            result[
                "metrics"
            ],
        )

        self.assertIn(
            "2.5",
            result[
                "metrics"
            ][
                "M16D"
            ],
        )

    def test_m17c_is_risk_auc_not_raw_accuracy(
        self,
    ):
        result = adapt_m17c()

        self.assertEqual(
            result[
                "state"
            ],
            TYPED_READY,
        )

        self.assertEqual(
            result[
                "metric_family"
            ],
            "RISK_STRATIFICATION",
        )

        self.assertIn(
            "error_roc_auc",
            result[
                "metrics"
            ],
        )

        self.assertNotIn(
            "accuracy",
            result[
                "metrics"
            ],
        )

    def test_m17d_router_metrics(
        self,
    ):
        result = adapt_m17d()

        self.assertEqual(
            result[
                "state"
            ],
            TYPED_READY,
        )

        metrics = result[
            "metrics"
        ]

        self.assertIn(
            "routing_coverage",
            metrics,
        )

        self.assertIn(
            "net_selection_advantage",
            metrics,
        )

        self.assertIn(
            "one_sided_exact_sign_p",
            metrics,
        )


class FullModelAuditTypedPerformanceTrancheBTests(
    SimpleTestCase
):
    def test_m16g_uses_risk_semantics(
        self,
    ):
        from predictions.services.full_model_audit_performance_typed import (
            TYPED_READY,
            adapt_m16g,
        )

        result = adapt_m16g()

        self.assertEqual(
            result[
                "state"
            ],
            TYPED_READY,
        )

        self.assertEqual(
            result[
                "metric_family"
            ],
            "RISK_STRATIFICATION",
        )

        metrics = result[
            "metrics"
        ]

        self.assertGreater(
            metrics[
                "n"
            ],
            0,
        )

        self.assertIn(
            "error_roc_auc",
            metrics,
        )

        self.assertNotIn(
            "accuracy",
            metrics,
        )

        self.assertFalse(
            metrics[
                "threshold_fitted"
            ]
        )

        self.assertFalse(
            metrics[
                "quartiles_are_routing_thresholds"
            ]
        )

    def test_m16l_uses_risk_semantics(
        self,
    ):
        from predictions.services.full_model_audit_performance_typed import (
            TYPED_READY,
            adapt_m16l,
        )

        result = adapt_m16l()

        self.assertEqual(
            result[
                "state"
            ],
            TYPED_READY,
        )

        self.assertEqual(
            result[
                "metric_family"
            ],
            "RISK_STRATIFICATION",
        )

        self.assertGreater(
            result[
                "metrics"
            ][
                "n"
            ],
            0,
        )

    def test_cross_market_v1_resolves_source_settlements(
        self,
    ):
        from predictions.services.full_model_audit_performance_typed import (
            TYPED_READY,
            adapt_cross_market_v1,
        )

        result = (
            adapt_cross_market_v1()
        )

        self.assertEqual(
            result[
                "state"
            ],
            TYPED_READY,
        )

        self.assertEqual(
            result[
                "metric_family"
            ],
            "CROSS_MARKET_SELECTION_PERFORMANCE",
        )

        overall = result[
            "metrics"
        ][
            "overall"
        ]

        self.assertGreater(
            overall[
                "selection_n"
            ],
            0,
        )

        self.assertGreater(
            overall[
                "settled_n"
            ],
            0,
        )

        self.assertIn(
            "by_market",
            result[
                "metrics"
            ],
        )

    def test_cross_market_v2_keeps_arms_separate(
        self,
    ):
        from predictions.services.full_model_audit_performance_typed import (
            TYPED_READY,
            adapt_cross_market_v2,
        )

        result = (
            adapt_cross_market_v2()
        )

        self.assertEqual(
            result[
                "state"
            ],
            TYPED_READY,
        )

        metrics = result[
            "metrics"
        ]

        self.assertIn(
            "by_arm",
            metrics,
        )

        self.assertTrue(
            metrics[
                "by_arm"
            ]
        )

        self.assertFalse(
            metrics[
                "cross_market_pooling_for_model_comparison"
            ]
        )

    def test_draw_shield_m16_uses_canonical_report(
        self,
    ):
        from predictions.services.full_model_audit_performance_typed import (
            TYPED_READY,
            adapt_draw_shield_m16,
        )

        result = (
            adapt_draw_shield_m16()
        )

        self.assertEqual(
            result[
                "state"
            ],
            TYPED_READY,
        )

        self.assertEqual(
            result[
                "metric_family"
            ],
            "COMPARATIVE_RISK_RESCUE",
        )

        self.assertTrue(
            result[
                "evidence"
            ][
                "report_is_authoritative"
            ]
        )

        self.assertIn(
            "shield_only_subset",
            result[
                "metrics"
            ],
        )

        self.assertIn(
            "draw_rescue",
            result[
                "metrics"
            ],
        )

    def test_draw_shield_m16b_uses_group_board(
        self,
    ):
        from predictions.services.full_model_audit_performance_typed import (
            TYPED_READY,
            adapt_draw_shield_m16b,
        )

        result = (
            adapt_draw_shield_m16b()
        )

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
                "group_count"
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
