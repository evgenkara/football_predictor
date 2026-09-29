import json

from unittest.mock import patch

from django.test import SimpleTestCase

from predictions.services import (
    full_model_audit_performance_typed_tranche_c as tranche_c,
)

from predictions.services.full_model_audit_performance_typed import (
    TYPED_READY,
)

from predictions.services.full_model_audit_performance_typed_tranche_d import (
    TRANCHE_C_PATH,
    TRANCHE_D_IDS,
    TRANCHE_D_ADAPTERS,
    adapt_m2b,
    adapt_m5,
    adapt_m8,
    build_tranche_d_audit,
    repo_root,
)


class FullModelAuditTypedPerformanceTrancheDTests(
    SimpleTestCase
):
    def test_all_ten_lineage_adapters_resolve(
        self,
    ):
        self.assertEqual(
            len(
                TRANCHE_D_ADAPTERS
            ),
            10,
        )

        for identifier, adapter in (
            TRANCHE_D_ADAPTERS.items()
        ):

            result = adapter()

            self.assertEqual(
                result[
                    "state"
                ],
                TYPED_READY,
                identifier,
            )

            self.assertEqual(
                result[
                    "metric_family"
                ],
                "HISTORICAL_1X2_PREDICTIVE_LINEAGE",
            )

    def test_m2b_has_specialist_and_archive_evidence(
        self,
    ):
        result = adapt_m2b()

        comparisons = result[
            "metrics"
        ][
            "common_comparisons"
        ]

        self.assertIn(
            "SPECIALIST_FP4A_DEVELOPMENT_2025",
            comparisons,
        )

        self.assertIn(
            "ARCHIVE_HOLDOUT_2026",
            comparisons,
        )

        self.assertTrue(
            comparisons[
                "SPECIALIST_FP4A_DEVELOPMENT_2025"
            ][
                "found"
            ]
        )

        self.assertTrue(
            comparisons[
                "ARCHIVE_HOLDOUT_2026"
            ][
                "found"
            ]
        )

    def test_m5_has_specialist_comparison(
        self,
    ):
        result = adapt_m5()

        comparisons = result[
            "metrics"
        ][
            "common_comparisons"
        ]

        self.assertTrue(
            comparisons[
                "SPECIALIST_FP4A_DEVELOPMENT_2025"
            ][
                "found"
            ]
        )

    def test_m8_is_separate_meta_epoch(
        self,
    ):
        result = adapt_m8()

        self.assertEqual(
            result[
                "metrics"
            ][
                "primary_epoch"
            ][
                "epoch"
            ],
            "M8_STACKER_TIME_VALIDATION",
        )

        self.assertFalse(
            result[
                "metrics"
            ][
                "cross_epoch_ranking_allowed"
            ]
        )

    def test_full_tranche_d_contract(
        self,
    ):
        payload = (
            build_tranche_d_audit()
        )

        summary = payload[
            "summary"
        ]

        self.assertEqual(
            summary[
                "analysis_units"
            ],
            52,
        )

        self.assertEqual(
            summary[
                "typed_ready"
            ],
            33,
        )

        self.assertEqual(
            summary[
                "non_predictive_ready"
            ],
            4,
        )

        self.assertEqual(
            summary[
                "needs_typed_adapter"
            ],
            15,
        )

        self.assertEqual(
            summary[
                "tranche_d_resolved"
            ],
            10,
        )

        contract = payload[
            "tranche_d_contract"
        ]

        self.assertEqual(
            contract[
                "predecessor_source"
            ],
            "FROZEN_TRANCHE_C_ARTIFACT",
        )

        self.assertEqual(
            contract[
                "predecessor_units_carried_forward"
            ],
            42,
        )

        self.assertFalse(
            contract[
                "predecessor_adapters_executed"
            ]
        )

    def test_predecessor_rows_are_exact_frozen_tranche_c_rows(
        self,
    ):
        frozen = json.loads(
            (
                repo_root()
                / TRANCHE_C_PATH
            ).read_text(
                encoding="utf-8"
            )
        )

        frozen_by_id = {
            row[
                "analysis_unit_id"
            ]:
                row
            for row in frozen[
                "units"
            ]
        }

        payload = build_tranche_d_audit()

        for row in payload[
            "units"
        ]:
            identifier = row[
                "analysis_unit_id"
            ]

            if identifier in TRANCHE_D_IDS:
                continue

            self.assertEqual(
                row,
                frozen_by_id[
                    identifier
                ],
                identifier,
            )

    def test_full_build_never_executes_predecessor_or_database_paths(
        self,
    ):
        forbidden = AssertionError(
            "Tranche D attempted dynamic predecessor work"
        )

        with (
            patch.object(
                tranche_c,
                "audit_unit",
                side_effect=forbidden,
            ),
            patch.object(
                tranche_c,
                "express_report_output",
                side_effect=forbidden,
            ),
            patch.object(
                tranche_c,
                "call_command",
                side_effect=forbidden,
            ),
            patch(
                "django.db.backends.utils.CursorWrapper.execute",
                side_effect=forbidden,
            ),
            patch(
                "django.db.backends.utils.CursorWrapper.executemany",
                side_effect=forbidden,
            ),
        ):
            payload = build_tranche_d_audit()

        self.assertEqual(
            payload[
                "summary"
            ][
                "tranche_d_resolved"
            ],
            10,
        )

    def test_scientific_guard(
        self,
    ):
        payload = (
            build_tranche_d_audit()
        )

        guard = payload[
            "scientific_guard"
        ]

        self.assertFalse(
            guard[
                "model_training"
            ]
        )

        self.assertFalse(
            guard[
                "model_fitting"
            ]
        )

        self.assertFalse(
            guard[
                "thresholds_fitted"
            ]
        )

        self.assertFalse(
            guard[
                "cross_epoch_ranking_performed"
            ]
        )

        self.assertFalse(
            guard[
                "product_policy_changed"
            ]
        )
