from django.test import SimpleTestCase

from predictions.services.full_model_audit_integrity import (
    ALIAS_TO_ANALYSIS_UNIT,
    KEEP_ANALYSIS_UNIT,
    RECOVERED_BASELINE_MODEL,
    RECOVERED_BENCHMARK_MODEL,
    build_integrity_inventory,
)


class FullModelAuditIntegrityTests(
    SimpleTestCase
):
    @classmethod
    def setUpClass(
        cls,
    ):
        super().setUpClass()

        cls.payload = (
            build_integrity_inventory()
        )

        cls.rows = {
            row[
                "canonical_id"
            ]:
                row
            for row in cls.payload[
                "integrity_catalog"
            ]
        }

        cls.final_ids = {
            row[
                "analysis_unit_id"
            ]
            for row in cls.payload[
                "final_analysis_units"
            ]
        }

    def test_v091_product_baseline_is_recovered(
        self,
    ):
        row = self.rows[
            "V091"
        ]

        self.assertEqual(
            row[
                "integrity_class"
            ],
            RECOVERED_BASELINE_MODEL,
        )

        self.assertTrue(
            row[
                "final_analysis_eligible"
            ]
        )

        self.assertIn(
            "V091",
            self.final_ids,
        )

    def test_v092_benchmark_is_recovered(
        self,
    ):
        row = self.rows[
            "V092"
        ]

        self.assertEqual(
            row[
                "integrity_class"
            ],
            RECOVERED_BENCHMARK_MODEL,
        )

        self.assertTrue(
            row[
                "final_analysis_eligible"
            ]
        )

        self.assertIn(
            "V092",
            self.final_ids,
        )

    def test_express_long_names_are_aliases_to_msx(
        self,
    ):
        expected = {
            "EXPRESS_1X2_SHADOW_060_V1":
                "MSX060",

            "EXPRESS_1X2_SHADOW_065_V1":
                "MSX065",

            "EXPRESS_1X2_SHADOW_065_070_V1":
                "MSX6570",

            "EXPRESS_1X2_SHADOW_065_070_DRAW027_V1":
                "MSX6570D",
        }

        for alias, target in expected.items():

            row = self.rows[
                alias
            ]

            self.assertEqual(
                row[
                    "integrity_class"
                ],
                ALIAS_TO_ANALYSIS_UNIT,
            )

            self.assertEqual(
                row[
                    "integrity_target"
                ],
                target,
            )

            self.assertNotIn(
                alias,
                self.final_ids,
            )

            self.assertIn(
                target,
                self.final_ids,
            )

    def test_cross_market_source_names_are_artifact_aliases(
        self,
    ):
        expected = {
            "CROSS_MARKET_DAILY_PORTFOLIO_V1":
                "CROSS_MARKET_PORTFOLIO_V1",

            "CROSS_MARKET_DAILY_PORTFOLIO_V2":
                "CROSS_MARKET_PORTFOLIO_V2",
        }

        for alias, target in expected.items():

            row = self.rows[
                alias
            ]

            self.assertEqual(
                row[
                    "integrity_class"
                ],
                ALIAS_TO_ANALYSIS_UNIT,
            )

            self.assertEqual(
                row[
                    "integrity_target"
                ],
                target,
            )

            self.assertNotIn(
                alias,
                self.final_ids,
            )

            self.assertIn(
                target,
                self.final_ids,
            )

    def test_candidate_outcome_v1_v2_are_preserved(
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
                    "integrity_class"
                ],
                KEEP_ANALYSIS_UNIT,
            )

            self.assertIn(
                identifier,
                self.final_ids,
            )

    def test_registered_frozen_models_remain_analysis_units(
        self,
    ):
        for identifier in (
            "M16D",
            "M16G",
            "M16L",
            "M17C",
            "M17D",
        ):
            self.assertIn(
                identifier,
                self.final_ids,
            )

    def test_msx_is_not_double_counted(
        self,
    ):
        for identifier in (
            "MSX060",
            "MSX065",
            "MSX6570",
            "MSX6570D",
        ):
            self.assertIn(
                identifier,
                self.final_ids,
            )

    def test_manual_integrity_backlog_is_empty(
        self,
    ):
        self.assertEqual(
            self.payload[
                "summary"
            ][
                "manual_integrity_review"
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


class FullModelAuditBaselineIdentityTests(
    SimpleTestCase
):
    def test_product_version_identity_normalization(
        self,
    ):
        from predictions.services.full_model_audit_integrity import (
            normalize_model_identity,
        )

        cases = {
            "v0.9.1":
                "V091",

            "V0.9.1":
                "V091",

            "V0_9_1":
                "V091",

            "V091":
                "V091",

            "magicscore_v091":
                "V091",
        }

        for raw, expected in cases.items():

            self.assertEqual(
                normalize_model_identity(
                    raw
                ),
                expected,
            )
