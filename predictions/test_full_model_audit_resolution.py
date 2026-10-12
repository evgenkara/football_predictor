from django.test import SimpleTestCase

from predictions.services.full_model_audit_resolution import (
    ALIAS_OF,
    ARTIFACT_EXPERIMENT,
    AUXILIARY_RESEARCH_UNIT,
    EXPRESS_POLICY,
    MODEL_REFERENCE,
    PRIMARY_REGISTERED_EXPERIMENT,
    SOURCE_RESEARCH_UNIT,
    build_resolution_inventory,
)


class FullModelAuditResolutionTests(
    SimpleTestCase
):
    @classmethod
    def setUpClass(
        cls,
    ):
        super().setUpClass()

        cls.payload = (
            build_resolution_inventory()
        )

        cls.rows = {
            row[
                "canonical_id"
            ]:
                row
            for row in cls.payload[
                "resolved_catalog"
            ]
        }

    def test_all_v11_entities_are_preserved(
        self,
    ):
        summary = self.payload[
            "summary"
        ]

        self.assertEqual(
            summary[
                "input_canonical_entities"
            ],
            summary[
                "resolved_entities"
            ],
        )

        self.assertEqual(
            summary[
                "input_canonical_entities"
            ],
            102,
        )

    def test_registered_experiments_are_primary(
        self,
    ):
        for identifier in (
            "M16D",
            "M16G",
            "M16L",
            "M17C",
            "M17D",
            "PREDICTABILITY_SHADOW_ROUTER_V0",
            "PREDICTABILITY_SHADOW_ROUTER_V01",
            "TELEGRAM_SELECTOR_ARENA_V1",
        ):
            row = self.rows[
                identifier
            ]

            self.assertEqual(
                row[
                    "resolution_class"
                ],
                PRIMARY_REGISTERED_EXPERIMENT,
            )

            self.assertTrue(
                row[
                    "pass_b_eligible"
                ]
            )

    def test_registered_shadow_source_names_are_aliases(
        self,
    ):
        expected = {
            "M16D_GOAL_DISTRIBUTION_SHADOW_V1":
                "M16D",

            "M16G_1X2_FRAGILITY_SHADOW_V1":
                "M16G",

            "M16L_TEMPORAL_MARKET_MOVEMENT_SHADOW_V1":
                "M16L",

            "M17C_BTTS_MODEL_DECISIVENESS_SHADOW_V1":
                "M17C",

            "M17D_GOAL_MARKET_ROUTER_SHADOW_V1":
                "M17D",
        }

        for alias, target in expected.items():

            row = self.rows[
                alias
            ]

            self.assertEqual(
                row[
                    "resolution_class"
                ],
                ALIAS_OF,
            )

            self.assertEqual(
                row[
                    "resolution_target"
                ],
                target,
            )

            self.assertFalse(
                row[
                    "pass_b_eligible"
                ]
            )

    def test_cross_model_audit_is_auxiliary(
        self,
    ):
        row = self.rows[
            "M16G_CROSS_MODEL_AUDIT_V1"
        ]

        self.assertEqual(
            row[
                "resolution_class"
            ],
            AUXILIARY_RESEARCH_UNIT,
        )

        self.assertFalse(
            row[
                "pass_b_eligible"
            ]
        )

    def test_pure_model_family_refs_are_not_analysis_units(
        self,
    ):
        for identifier in (
            "M0",
            "M1",
            "M10",
            "M10R",
            "M13",
            "M13U",
            "M14",
            "M18",
            "M19",
            "M2",
            "M2B",
            "V091",
            "V092",
        ):
            row = self.rows[
                identifier
            ]

            self.assertEqual(
                row[
                    "resolution_class"
                ],
                MODEL_REFERENCE,
            )

            self.assertFalse(
                row[
                    "pass_b_eligible"
                ]
            )

    def test_artifact_experiments_remain_analysis_units(
        self,
    ):
        for identifier in (
            "BTTS_M13_V1",
            "MARKET_RESIDUAL_M10_V1",
            "TOTALS_M14_V1",
            "DOUBLE_CHANCE_M15_V1",
            "CROSS_MARKET_PORTFOLIO_V1",
            "CROSS_MARKET_PORTFOLIO_V2",
        ):
            row = self.rows[
                identifier
            ]

            self.assertEqual(
                row[
                    "resolution_class"
                ],
                ARTIFACT_EXPERIMENT,
            )

            self.assertTrue(
                row[
                    "pass_b_eligible"
                ]
            )

    def test_known_artifact_auxiliaries_are_excluded(
        self,
    ):
        for identifier in (
            "CANDIDATE_OUTCOME_V2_BACKTEST",
            "MODEL_ARENA_V1",
            "TELEGRAM_SELECTOR_OBSERVATION_V1",
        ):
            row = self.rows[
                identifier
            ]

            self.assertEqual(
                row[
                    "resolution_class"
                ],
                AUXILIARY_RESEARCH_UNIT,
            )

            self.assertFalse(
                row[
                    "pass_b_eligible"
                ]
            )

    def test_express_policies_are_first_class_analysis_units(
        self,
    ):
        for identifier in (
            "MSX060",
            "MSX065",
            "MSX6570",
            "MSX6570D",
            "EXPRESS_1X2_SHADOW_060_V1",
            "EXPRESS_1X2_SHADOW_065_V1",
            "EXPRESS_1X2_SHADOW_065_070_V1",
            "EXPRESS_1X2_SHADOW_065_070_DRAW027_V1",
        ):
            row = self.rows[
                identifier
            ]

            self.assertEqual(
                row[
                    "resolution_class"
                ],
                EXPRESS_POLICY,
            )

            self.assertTrue(
                row[
                    "pass_b_eligible"
                ]
            )

    def test_source_research_models_remain_analysis_units(
        self,
    ):
        for identifier in (
            "ASIAN_HANDICAP_M18",
            "TEAM_TOTALS_M19",
            "REGIME_ROUTER_M11",
            "M10R_MARKET_RESIDUAL_SHADOW_V1",
            "M13U_BTTS_SHADOW_V1",
            "M14_25_SHADOW",
        ):
            row = self.rows[
                identifier
            ]

            self.assertEqual(
                row[
                    "resolution_class"
                ],
                SOURCE_RESEARCH_UNIT,
            )

            self.assertTrue(
                row[
                    "pass_b_eligible"
                ]
            )

    def test_no_performance_is_calculated(
        self,
    ):
        guard = self.payload[
            "scientific_guard"
        ]

        self.assertFalse(
            guard[
                "settlement_payload_read"
            ]
        )

        self.assertFalse(
            guard[
                "outcome_payload_read"
            ]
        )

        self.assertFalse(
            guard[
                "accuracy_calculated"
            ]
        )

        self.assertFalse(
            guard[
                "roi_calculated"
            ]
        )

    def test_resolution_is_complete(
        self,
    ):
        self.assertEqual(
            self.payload[
                "summary"
            ][
                "manual_resolution_needed"
            ],
            0,
        )
