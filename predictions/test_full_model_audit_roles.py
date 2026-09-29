from django.test import SimpleTestCase

from predictions.services.full_model_audit_roles import (
    ALIAS_ONLY,
    DATA_AUDIT,
    EVIDENCE_DATASET,
    MULTI_TARGET_PREDICTOR,
    PORTFOLIO_POLICY,
    RISK_SIGNAL,
    RISK_TRANSFORMER,
    ROUTER,
    SELECTION_POLICY,
    build_role_audit,
)


class FullModelAuditRoleTests(
    SimpleTestCase
):
    @classmethod
    def setUpClass(
        cls,
    ):
        super().setUpClass()

        cls.payload = (
            build_role_audit()
        )

        cls.rows = {
            row[
                "analysis_unit_id"
            ]:
                row
            for row in cls.payload[
                "role_catalog"
            ]
        }

        cls.hardened = {
            row[
                "analysis_unit_id"
            ]
            for row in cls.payload[
                "hardened_analysis_units"
            ]
        }

    def test_hardened_unit_count(
        self,
    ):
        summary = self.payload[
            "summary"
        ]

        self.assertEqual(
            summary[
                "v1_3_analysis_units"
            ],
            57,
        )

        self.assertEqual(
            summary[
                "duplicate_aliases"
            ],
            5,
        )

        self.assertEqual(
            summary[
                "hardened_analysis_units"
            ],
            52,
        )

    def test_new_shadow_aliases_are_removed(
        self,
    ):
        expected = {
            "M10R_MARKET_RESIDUAL_SHADOW_V1":
                "MARKET_RESIDUAL_M10_V1",

            "M12_DAILY_RELIABILITY_PROSPECTIVE_SHADOW_V1":
                "DAILY_SELECTOR_M12_V1",

            "M13U_BTTS_SHADOW_V1":
                "BTTS_M13_V1",

            "M14_25_SHADOW":
                "TOTALS_M14_V1",

            "M15_DOUBLE_CHANCE_SHADOW":
                "DOUBLE_CHANCE_M15_V1",
        }

        for alias, target in expected.items():

            self.assertEqual(
                self.rows[
                    alias
                ][
                    "unit_role"
                ],
                ALIAS_ONLY,
            )

            self.assertEqual(
                self.rows[
                    alias
                ][
                    "role_target"
                ],
                target,
            )

            self.assertNotIn(
                alias,
                self.hardened,
            )

            self.assertIn(
                target,
                self.hardened,
            )

    def test_signals_do_not_use_raw_accuracy_semantics(
        self,
    ):
        for identifier in (
            "ERROR_GATE_M9",
            "M16G",
            "M16L",
            "M17C",
        ):
            row = self.rows[
                identifier
            ]

            self.assertEqual(
                row[
                    "unit_role"
                ],
                RISK_SIGNAL,
            )

            self.assertEqual(
                row[
                    "typed_adapter_family"
                ],
                "RISK_STRATIFICATION",
            )

    def test_draw_shields_are_risk_transformers(
        self,
    ):
        for identifier in (
            "DRAW_SHIELD_M16_V1",
            "DRAW_SHIELD_M16B_V1",
        ):
            self.assertEqual(
                self.rows[
                    identifier
                ][
                    "unit_role"
                ],
                RISK_TRANSFORMER,
            )

    def test_cross_market_units_are_portfolios(
        self,
    ):
        for identifier in (
            "CROSS_MARKET_PORTFOLIO_V1",
            "CROSS_MARKET_PORTFOLIO_V2",
        ):
            self.assertEqual(
                self.rows[
                    identifier
                ][
                    "unit_role"
                ],
                PORTFOLIO_POLICY,
            )

    def test_m16d_is_multi_target_predictor(
        self,
    ):
        self.assertEqual(
            self.rows[
                "M16D"
            ][
                "unit_role"
            ],
            MULTI_TARGET_PREDICTOR,
        )

    def test_routers_use_routing_semantics(
        self,
    ):
        for identifier in (
            "M16_GOAL_MARKET_ROUTER_V1",
            "M17D",
            "PREDICTABILITY_SHADOW_ROUTER_V0",
            "PREDICTABILITY_SHADOW_ROUTER_V01",
            "REGIME_ROUTER_M11",
        ):
            self.assertEqual(
                self.rows[
                    identifier
                ][
                    "unit_role"
                ],
                ROUTER,
            )

    def test_selectors_use_selection_semantics(
        self,
    ):
        for identifier in (
            "DAILY_SELECTOR_M12_V1",
            "MSX060",
            "MSX065",
            "MSX6570",
            "MSX6570D",
            "TELEGRAM_SELECTOR_ARENA_V1",
        ):
            self.assertEqual(
                self.rows[
                    identifier
                ][
                    "unit_role"
                ],
                SELECTION_POLICY,
            )

    def test_non_predictive_units_are_explicit(
        self,
    ):
        for identifier in (
            "CANDIDATE_OUTCOME_V1",
            "CANDIDATE_OUTCOME_V2",
        ):
            row = self.rows[
                identifier
            ]

            self.assertEqual(
                row[
                    "unit_role"
                ],
                EVIDENCE_DATASET,
            )

            self.assertFalse(
                row[
                    "predictive_performance_applicable"
                ]
            )

        for identifier in (
            "ODDS_MICROSTRUCTURE_V1",
            "ODDS_MICROSTRUCTURE_V2",
        ):
            row = self.rows[
                identifier
            ]

            self.assertEqual(
                row[
                    "unit_role"
                ],
                DATA_AUDIT,
            )

            self.assertFalse(
                row[
                    "predictive_performance_applicable"
                ]
            )

    def test_role_backlog_is_empty(
        self,
    ):
        self.assertEqual(
            self.payload[
                "summary"
            ][
                "role_classification_backlog"
            ],
            0,
        )

    def test_scientific_guard_is_outcome_blind(
        self,
    ):
        guard = self.payload[
            "scientific_guard"
        ]

        self.assertFalse(
            guard[
                "outcome_payload_read"
            ]
        )

        self.assertFalse(
            guard[
                "settlement_payload_read"
            ]
        )

        self.assertFalse(
            guard[
                "performance_recalculated"
            ]
        )

        self.assertFalse(
            guard[
                "product_policy_changed"
            ]
        )
