import builtins
import io
import json
import socket

from datetime import datetime as RealDateTime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import call_command
from django.test import SimpleTestCase

from predictions.services import (
    full_model_audit_performance_typed_tranche_d as tranche_d,
)
from predictions.services import (
    full_model_audit_performance_typed_tranche_e as tranche_e,
)
from predictions.services.full_model_audit_performance_typed import TYPED_READY
from predictions.services.full_model_audit_performance_typed_tranche_e import (
    EVIDENCE_MANIFEST_PATH,
    EXPECTED_EVIDENCE_BYTES,
    PREDECESSOR_SHA256,
    TARGET_SELECTION_PATH,
    TRANCHE_D_PATH,
    TRANCHE_E_ADAPTERS,
    TRANCHE_E_IDS,
    VARIANTS,
    adapt_base,
    adapt_compact,
    adapt_rich,
    adapt_xg,
    build_tranche_e_audit,
    canonical_bytes,
    evidence_path,
    repo_root,
    sha256_file,
    verify_evidence_bundle,
)


class FullModelAuditTypedPerformanceTrancheETests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.manifest, cls.evidence_index, cls.selection = verify_evidence_bundle()
        cls.payload = build_tranche_e_audit()
        cls.by_id = {
            row["analysis_unit_id"]: row
            for row in cls.payload["units"]
        }

    def test_exact_target_set_is_four_units(self):
        self.assertEqual(len(TRANCHE_E_IDS), 4)
        self.assertEqual(set(TRANCHE_E_ADAPTERS), TRANCHE_E_IDS)
        self.assertEqual(
            set(self.payload["tranche_e_contract"]["requested_units"]),
            TRANCHE_E_IDS,
        )

    def test_all_four_adapters_resolve_typed_ready(self):
        for identifier in TRANCHE_E_IDS:
            self.assertEqual(self.by_id[identifier]["state"], TYPED_READY)

    def test_historical_evidence_scope_is_explicit(self):
        for identifier in TRANCHE_E_IDS:
            self.assertEqual(
                self.by_id[identifier]["evidence_scope"],
                "HISTORICAL_DEVELOPMENT_ONLY",
            )

    def test_prospective_validation_is_false(self):
        for identifier in TRANCHE_E_IDS:
            self.assertIs(self.by_id[identifier]["prospective_validated"], False)

    def test_product_validation_is_false(self):
        for identifier in TRANCHE_E_IDS:
            self.assertIs(self.by_id[identifier]["product_validated"], False)

    def test_predecessor_d_sha_is_verified(self):
        self.assertEqual(sha256_file(repo_root() / TRANCHE_D_PATH), PREDECESSOR_SHA256)
        self.assertEqual(
            self.payload["input_contract"]["tranche_d_sha256"],
            PREDECESSOR_SHA256,
        )

    def test_non_e_predecessor_rows_are_exact_dictionary_copies(self):
        frozen = json.loads(
            (repo_root() / TRANCHE_D_PATH).read_text(encoding="utf-8")
        )
        frozen_by_id = {
            row["analysis_unit_id"]: row
            for row in frozen["units"]
        }
        for row in self.payload["units"]:
            identifier = row["analysis_unit_id"]
            if identifier not in TRANCHE_E_IDS:
                self.assertEqual(row, frozen_by_id[identifier], identifier)

    def test_tranche_d_adapters_are_never_executed(self):
        forbidden = AssertionError("Tranche E executed a Tranche D adapter")
        poisoned = {
            identifier: lambda **kwargs: (_ for _ in ()).throw(forbidden)
            for identifier in tranche_d.TRANCHE_D_ADAPTERS
        }
        with (
            patch.object(tranche_d, "build_tranche_d_audit", side_effect=forbidden),
            patch.dict(tranche_d.TRANCHE_D_ADAPTERS, poisoned, clear=True),
        ):
            payload = build_tranche_e_audit()
        self.assertEqual(payload["summary"]["tranche_e_resolved"], 4)

    def test_build_never_invokes_database_execute(self):
        forbidden = AssertionError("Tranche E attempted database work")
        with (
            patch(
                "django.db.backends.utils.CursorWrapper.execute",
                side_effect=forbidden,
            ),
            patch(
                "django.db.backends.utils.CursorWrapper.executemany",
                side_effect=forbidden,
            ),
        ):
            build_tranche_e_audit()

    def test_build_never_uses_network(self):
        forbidden = AssertionError("Tranche E attempted network work")
        with (
            patch.object(socket, "create_connection", side_effect=forbidden),
            patch.object(socket.socket, "connect", side_effect=forbidden),
        ):
            build_tranche_e_audit()

    def test_manifest_validates_before_first_adapter(self):
        verified_paths = set()
        expected_paths = {
            entry["physical_path"].resolve()
            for entry in self.evidence_index.values()
        }
        real_sha256 = tranche_e.sha256_file

        class AdapterReached(Exception):
            pass

        def recording_sha(path):
            digest = real_sha256(path)
            if path.resolve() in expected_paths:
                verified_paths.add(path.resolve())
            return digest

        def stop(**kwargs):
            self.assertEqual(verified_paths, expected_paths)
            raise AdapterReached

        with (
            patch.object(tranche_e, "sha256_file", side_effect=recording_sha),
            patch.object(tranche_e, "adapt_base", side_effect=stop),
            patch.dict(
                tranche_e.TRANCHE_E_ADAPTERS,
                {"COHERENT_TOTALS_M16": stop},
            ),
            self.assertRaises(AdapterReached),
        ):
            build_tranche_e_audit()

    def test_missing_evidence_fails_closed(self):
        target = evidence_path(
            VARIANTS["COHERENT_TOTALS_M16"]["report"],
            self.evidence_index,
        ).resolve()
        real_is_file = Path.is_file

        def missing(path):
            if path.resolve() == target:
                return False
            return real_is_file(path)

        with (
            patch.object(Path, "is_file", autospec=True, side_effect=missing),
            patch.object(tranche_e, "adapt_coherent_totals") as adapter,
            self.assertRaisesRegex(
                RuntimeError,
                "Unexpected or missing Tranche E evidence file",
            ),
        ):
            build_tranche_e_audit()
        adapter.assert_not_called()

    def test_tampered_evidence_fails_closed(self):
        target = evidence_path(
            VARIANTS["COHERENT_TOTALS_M16_XG"]["rows"],
            self.evidence_index,
        ).resolve()
        real_sha256 = tranche_e.sha256_file

        def tampered(path):
            if path.resolve() == target:
                return "0" * 64
            return real_sha256(path)

        with (
            patch.object(tranche_e, "sha256_file", side_effect=tampered),
            patch.object(tranche_e, "adapt_coherent_totals") as adapter,
            self.assertRaisesRegex(RuntimeError, "SHA-256 mismatch"),
        ):
            build_tranche_e_audit()
        adapter.assert_not_called()

    def test_summary_metrics_reconcile_with_rows(self):
        for identifier in TRANCHE_E_IDS:
            reconciliation = self.by_id[identifier]["metrics"]["reconciliation"]
            self.assertTrue(reconciliation["all_claimed_metrics_reconciled"])
            self.assertEqual(reconciliation["numerical_tolerance"], 1e-12)

    def test_base_row_count(self):
        self.assertEqual(
            self.by_id["COHERENT_TOTALS_M16"]["metrics"]["population"]["n"],
            1685,
        )

    def test_compact_row_count(self):
        self.assertEqual(
            self.by_id["COHERENT_TOTALS_M16_COMPACT"]["metrics"]["population"]["n"],
            581,
        )

    def test_rich_row_count(self):
        self.assertEqual(
            self.by_id["COHERENT_TOTALS_M16_RICH"]["metrics"]["population"]["n"],
            514,
        )

    def test_xg_row_count(self):
        self.assertEqual(
            self.by_id["COHERENT_TOTALS_M16_XG"]["metrics"]["population"]["n"],
            508,
        )

    def test_compact_fold_chronology_is_valid(self):
        chronology = self.by_id["COHERENT_TOTALS_M16_COMPACT"]["metrics"][
            "chronology"
        ]
        self.assertEqual(chronology["fold_count"], 4)
        self.assertTrue(chronology["all_rows_pre_cutoff"])
        self.assertEqual(sum(fold["validation_n"] for fold in chronology["folds"]), 581)

    def test_xg_fold_chronology_is_valid(self):
        chronology = self.by_id["COHERENT_TOTALS_M16_XG"]["metrics"][
            "chronology"
        ]
        self.assertEqual(chronology["fold_count"], 4)
        self.assertTrue(chronology["all_rows_pre_cutoff"])
        self.assertEqual(sum(fold["validation_n"] for fold in chronology["folds"]), 508)

    def test_probability_complement_holds_where_rows_support_it(self):
        for identifier in ("COHERENT_TOTALS_M16", "COHERENT_TOTALS_M16_RICH"):
            coherence = self.by_id[identifier]["metrics"]["probability_complement"]
            self.assertTrue(coherence["verified"])
            self.assertLessEqual(coherence["max_abs_error"], 1e-12)

    def test_rich_eligibility_restriction_is_explicit(self):
        population = self.by_id["COHERENT_TOTALS_M16_RICH"]["metrics"]["population"]
        self.assertEqual(
            population["restriction"],
            "EXACT_514_ROW_RICH_FEATURE_ELIGIBLE_SUBSET",
        )
        self.assertTrue(population["not_comparable_as_raw_n_to_base"])

    def test_xg_eligibility_restriction_is_explicit(self):
        population = self.by_id["COHERENT_TOTALS_M16_XG"]["metrics"]["population"]
        self.assertEqual(
            population["restriction"],
            "EXACT_508_ROW_XG_ELIGIBLE_OOF",
        )
        self.assertTrue(population["not_comparable_as_raw_n_to_base"])

    def test_negative_evidence_status_is_explicit(self):
        for identifier in (
            "COHERENT_TOTALS_M16_COMPACT",
            "COHERENT_TOTALS_M16_RICH",
            "COHERENT_TOTALS_M16_XG",
        ):
            row = self.by_id[identifier]
            self.assertEqual(row["result_direction"], "NEGATIVE")
            self.assertIs(row["historical_improvement_demonstrated"], False)
            self.assertEqual(row["state"], TYPED_READY)

    def test_builds_under_different_wall_clocks_are_byte_identical(self):
        class FirstClock(RealDateTime):
            @classmethod
            def now(cls, tz=None):
                return cls.fromisoformat("2031-01-01T00:00:00+00:00")

        class SecondClock(RealDateTime):
            @classmethod
            def now(cls, tz=None):
                return cls.fromisoformat("2041-01-01T00:00:00+00:00")

        with patch.object(tranche_e, "datetime", FirstClock):
            first = build_tranche_e_audit()
        with patch.object(tranche_e, "datetime", SecondClock):
            second = build_tranche_e_audit()
        self.assertEqual(canonical_bytes(first), canonical_bytes(second))
        self.assertEqual(first["generated_at"], self.manifest["canonical_generated_at"])

    def test_original_worktree_evidence_paths_are_never_read(self):
        original_builtins_open = builtins.open
        original_io_open = io.open
        with (
            patch("builtins.open", wraps=original_builtins_open) as builtins_open,
            patch("io.open", wraps=original_io_open) as io_open,
        ):
            build_tranche_e_audit()

        opened = []
        for mocked_open in (builtins_open, io_open):
            for call in mocked_open.call_args_list:
                if call.args:
                    opened.append(str(call.args[0]))

        forbidden = tuple(
            str(repo_root() / Path(path).parent)
            for path in {
                config[key]
                for config in VARIANTS.values()
                for key in ("report", "rows")
            }
        )
        self.assertFalse(
            [path for path in opened if any(path.startswith(root) for root in forbidden)]
        )

    def test_manifest_inventory_and_bytes_are_exact(self):
        self.assertEqual(self.manifest["evidence_count"], 8)
        self.assertEqual(self.manifest["total_bytes"], EXPECTED_EVIDENCE_BYTES)
        self.assertEqual(
            sum(entry["size_bytes"] for entry in self.manifest["files"]),
            EXPECTED_EVIDENCE_BYTES,
        )
        selected_paths = {
            path
            for item in self.selection["recommended_tranche_e"]
            for path in item["evidence_artifacts"]
        }
        self.assertEqual(set(self.evidence_index), selected_paths)

    def test_comparators_are_paired_on_each_variant_population(self):
        for identifier in TRANCHE_E_IDS:
            comparisons = self.by_id[identifier]["metrics"]["paired_comparisons"]
            population_n = self.by_id[identifier]["metrics"]["population"]["n"]
            for comparison in comparisons.values():
                self.assertTrue(comparison["same_evaluation_population"])
                self.assertEqual(comparison["population_n"], population_n)

    def test_remaining_backlog_is_exactly_eleven(self):
        frozen = json.loads(
            (repo_root() / TRANCHE_D_PATH).read_text(encoding="utf-8")
        )
        expected = sorted(set(frozen["adapter_backlog"]) - TRANCHE_E_IDS)
        self.assertEqual(self.payload["adapter_backlog"], expected)
        self.assertEqual(len(expected), 11)

    def test_management_command_writes_without_db_or_network(self):
        forbidden = AssertionError("Tranche E command attempted external work")
        with TemporaryDirectory() as temporary:
            output_root = Path(temporary) / "pass_b2_typed_tranche_e"
            with (
                patch.object(tranche_e, "OUTPUT_ROOT", output_root),
                patch(
                    "django.db.backends.utils.CursorWrapper.execute",
                    side_effect=forbidden,
                ),
                patch(
                    "django.db.backends.utils.CursorWrapper.executemany",
                    side_effect=forbidden,
                ),
                patch.object(socket, "create_connection", side_effect=forbidden),
            ):
                call_command(
                    "audit_magicscore_model_performance_typed_tranche_e",
                    stdout=io.StringIO(),
                )
            self.assertEqual(
                {path.name for path in output_root.iterdir()},
                {
                    "typed_adapter_backlog.json",
                    "typed_performance.json",
                    "typed_performance.txt",
                },
            )

    def test_target_selection_and_manifest_are_inside_declared_contract(self):
        self.assertTrue((repo_root() / TARGET_SELECTION_PATH).is_file())
        self.assertTrue((repo_root() / EVIDENCE_MANIFEST_PATH).is_file())
        self.assertEqual(
            self.selection["source_tranche_d_sha256"],
            PREDECESSOR_SHA256,
        )

    def test_adapter_functions_share_one_framework(self):
        for adapter in (adapt_base, adapt_compact, adapt_rich, adapt_xg):
            result = adapter(evidence_index=self.evidence_index)
            self.assertEqual(result["adapter"], "COHERENT_TOTALS_HISTORICAL_VARIANT")
            self.assertEqual(result["metric_family"], "BINARY_TOTALS_OU25_PROBABILITY")
