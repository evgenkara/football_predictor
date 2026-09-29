import builtins
import io
import json
import socket

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import call_command
from django.test import SimpleTestCase

from predictions.services import (
    full_model_audit_performance_typed_tranche_c as tranche_c,
)
from predictions.services import (
    full_model_audit_performance_typed_tranche_d as tranche_d,
)

from predictions.services.full_model_audit_performance_typed import (
    TYPED_READY,
)

from predictions.services.full_model_audit_performance_typed_tranche_d import (
    ARCHIVE_HOLDOUT_REPORT,
    EVIDENCE_MANIFEST_PATH,
    POST_HOLDOUT_REPORT,
    SPECIALIST_REPORT,
    TRANCHE_C_PATH,
    TRANCHE_D_IDS,
    TRANCHE_D_ADAPTERS,
    adapt_m0,
    adapt_m2b,
    adapt_m5,
    adapt_m8,
    build_tranche_d_audit,
    evidence_path,
    repo_root,
    verify_evidence_bundle,
)


class FullModelAuditTypedPerformanceTrancheDTests(
    SimpleTestCase
):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        (
            cls.evidence_manifest,
            cls.evidence_index,
        ) = verify_evidence_bundle()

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

            result = adapter(
                evidence_index=self.evidence_index,
            )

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
        result = adapt_m2b(
            evidence_index=self.evidence_index,
        )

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
        result = adapt_m5(
            evidence_index=self.evidence_index,
        )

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
        result = adapt_m8(
            evidence_index=self.evidence_index,
        )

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

    def test_entire_evidence_bundle_is_verified_before_first_adapter(
        self,
    ):
        verified_paths = set()
        expected_paths = {
            entry[
                "physical_path"
            ]
            for entry in self.evidence_index.values()
        }
        real_sha256_file = tranche_d.sha256_file

        class AdapterReached(Exception):
            pass

        def recording_sha256(path):
            verified_paths.add(
                path.resolve()
            )
            return real_sha256_file(
                path
            )

        def stop_at_first_adapter(*args, **kwargs):
            self.assertTrue(
                expected_paths.issubset(
                    verified_paths
                )
            )
            raise AdapterReached

        with (
            patch.object(
                tranche_d,
                "sha256_file",
                side_effect=recording_sha256,
            ),
            patch.object(
                tranche_d,
                "audit_unit",
                side_effect=stop_at_first_adapter,
            ),
            self.assertRaises(
                AdapterReached
            ),
        ):
            build_tranche_d_audit()

    def test_modified_evidence_fails_closed_before_adaptation(
        self,
    ):
        target = evidence_path(
            SPECIALIST_REPORT,
            self.evidence_index,
        )
        real_sha256_file = tranche_d.sha256_file

        def modified_sha256(path):
            if path.resolve() == target:
                return "0" * 64
            return real_sha256_file(
                path
            )

        with (
            patch.object(
                tranche_d,
                "sha256_file",
                side_effect=modified_sha256,
            ),
            patch.object(
                tranche_d,
                "audit_unit",
            ) as adapter,
            self.assertRaisesRegex(
                RuntimeError,
                "SHA-256 mismatch",
            ),
        ):
            build_tranche_d_audit()

        adapter.assert_not_called()

    def test_missing_evidence_fails_closed_before_adaptation(
        self,
    ):
        target = evidence_path(
            ARCHIVE_HOLDOUT_REPORT,
            self.evidence_index,
        )
        real_is_file = Path.is_file

        def missing_is_file(path):
            if path.resolve() == target:
                return False
            return real_is_file(
                path
            )

        with (
            patch.object(
                Path,
                "is_file",
                autospec=True,
                side_effect=missing_is_file,
            ),
            patch.object(
                tranche_d,
                "audit_unit",
            ) as adapter,
            self.assertRaisesRegex(
                RuntimeError,
                "evidence file is missing",
            ),
        ):
            build_tranche_d_audit()

        adapter.assert_not_called()

    def test_build_is_deterministic_across_wall_clock_changes(
        self,
    ):
        with patch.object(
            tranche_d,
            "datetime",
        ) as first_clock:
            first_clock.now.return_value.isoformat.return_value = (
                "2031-01-01T00:00:00+00:00"
            )
            first = build_tranche_d_audit()

        with patch.object(
            tranche_d,
            "datetime",
        ) as second_clock:
            second_clock.now.return_value.isoformat.return_value = (
                "2041-01-01T00:00:00+00:00"
            )
            second = build_tranche_d_audit()

        self.assertEqual(
            first,
            second,
        )
        self.assertEqual(
            first[
                "generated_at"
            ],
            self.evidence_manifest[
                "canonical_generated_at"
            ],
        )

    def test_build_never_opens_original_evidence_locations(
        self,
    ):
        original_builtins_open = builtins.open
        original_io_open = io.open

        with (
            patch(
                "builtins.open",
                wraps=original_builtins_open,
            ) as builtins_open,
            patch(
                "io.open",
                wraps=original_io_open,
            ) as io_open,
        ):
            build_tranche_d_audit()

        opened = []

        for mocked_open in (
            builtins_open,
            io_open,
        ):
            for call in mocked_open.call_args_list:
                if call.args:
                    opened.append(
                        str(
                            call.args[0]
                        )
                    )

        forbidden_roots = (
            str(
                repo_root()
                / "artifacts/model_arena/v1"
            ),
            str(
                repo_root()
                / "artifacts/model_arena/fp4a_v2"
            ),
            str(
                repo_root()
                / "artifacts/audits/full_model_audit_v1_4/pass_a_roles"
            ),
        )

        self.assertFalse([
            path
            for path in opened
            if path.startswith(
                forbidden_roots
            )
        ])

    def test_irrelevant_comparison_reports_are_not_loaded_by_m0(
        self,
    ):
        with patch.object(
            tranche_d,
            "load_evidence_json",
            wraps=tranche_d.load_evidence_json,
        ) as load_json:
            adapt_m0(
                evidence_index=self.evidence_index,
            )

        loaded_provenance = [
            call.args[0]
            for call in load_json.call_args_list
        ]

        self.assertNotIn(
            SPECIALIST_REPORT,
            loaded_provenance,
        )
        self.assertNotIn(
            ARCHIVE_HOLDOUT_REPORT,
            loaded_provenance,
        )
        self.assertNotIn(
            POST_HOLDOUT_REPORT,
            loaded_provenance,
        )

    def test_management_command_writes_without_db_or_network(
        self,
    ):
        forbidden = AssertionError(
            "Tranche D command attempted external work"
        )

        with TemporaryDirectory() as temporary:
            output_root = (
                Path(
                    temporary
                )
                / "pass_b2_typed_tranche_d"
            )

            with (
                patch.object(
                    tranche_d,
                    "OUTPUT_ROOT",
                    output_root,
                ),
                patch(
                    "django.db.backends.utils.CursorWrapper.execute",
                    side_effect=forbidden,
                ),
                patch(
                    "django.db.backends.utils.CursorWrapper.executemany",
                    side_effect=forbidden,
                ),
                patch.object(
                    socket,
                    "create_connection",
                    side_effect=forbidden,
                ),
            ):
                call_command(
                    "audit_magicscore_model_performance_typed_tranche_d",
                    json=True,
                    stdout=io.StringIO(),
                )

            self.assertEqual(
                {
                    path.name
                    for path in output_root.iterdir()
                },
                {
                    "typed_adapter_backlog.json",
                    "typed_performance.json",
                    "typed_performance.txt",
                },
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
