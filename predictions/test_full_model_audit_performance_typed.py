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
