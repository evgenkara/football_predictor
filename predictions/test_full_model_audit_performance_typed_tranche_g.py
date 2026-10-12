import builtins
import io
import json
import math
import socket

from datetime import datetime as RealDateTime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import call_command
from django.test import SimpleTestCase

from predictions.services import full_model_audit_performance_typed_tranche_d as tranche_d
from predictions.services import full_model_audit_performance_typed_tranche_e as tranche_e
from predictions.services import full_model_audit_performance_typed_tranche_f as tranche_f
from predictions.services import full_model_audit_performance_typed_tranche_g as tranche_g
from predictions.services.full_model_audit_performance_typed import TYPED_READY
from predictions.services.full_model_audit_performance_typed_tranche_g import (
    EVIDENCE_MANIFEST_PATH,
    EVIDENCE_ROOT,
    EXPECTED_EVIDENCE_BYTES,
    M16E,
    M16F,
    PREDECESSOR_SHA256,
    SOURCES,
    TRANCHE_F_PATH,
    TRANCHE_G_ADAPTERS,
    TRANCHE_G_IDS,
    build_tranche_g_audit,
    canonical_bytes,
    evidence_path,
    repo_root,
    sha256_file,
    verify_evidence_bundle,
)


class FullModelAuditTypedPerformanceTrancheGTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.manifest, cls.evidence_index, cls.selection = verify_evidence_bundle()
        cls.payload = build_tranche_g_audit()
        cls.by_id = {row["analysis_unit_id"]: row for row in cls.payload["units"]}

    def test_01_exact_target_ids(self):
        self.assertEqual(TRANCHE_G_IDS, {M16E, M16F})
        self.assertEqual(set(TRANCHE_G_ADAPTERS), TRANCHE_G_IDS)

    def test_02_both_resolve_typed_ready(self):
        self.assertTrue(all(self.by_id[item]["state"] == TYPED_READY for item in TRANCHE_G_IDS))

    def test_03_evidence_scope_is_explicit(self):
        self.assertTrue(all(self.by_id[item]["evidence_scope"] == "HISTORICAL_STRUCTURAL_VALIDATION" for item in TRANCHE_G_IDS))

    def test_04_validation_flags_are_truthful(self):
        for item in TRANCHE_G_IDS:
            self.assertIs(self.by_id[item]["prospective_validated"], False)
            self.assertIs(self.by_id[item]["product_validated"], False)

    def test_05_predecessor_f_sha_is_verified(self):
        self.assertEqual(sha256_file(repo_root() / TRANCHE_F_PATH), PREDECESSOR_SHA256)
        self.assertEqual(self.payload["input_contract"]["tranche_f_sha256"], PREDECESSOR_SHA256)

    def test_06_all_50_non_g_predecessors_are_exact(self):
        frozen = json.loads((repo_root() / TRANCHE_F_PATH).read_text(encoding="utf-8"))
        frozen_by_id = {row["analysis_unit_id"]: row for row in frozen["units"]}
        carried = [row for row in self.payload["units"] if row["analysis_unit_id"] not in TRANCHE_G_IDS]
        self.assertEqual(len(carried), 50)
        for row in carried:
            self.assertEqual(row, frozen_by_id[row["analysis_unit_id"]])

    def test_07_f_e_d_adapters_are_never_executed(self):
        forbidden = AssertionError("earlier adapter executed")
        with (
            patch.object(tranche_f, "build_tranche_f_audit", side_effect=forbidden),
            patch.object(tranche_e, "build_tranche_e_audit", side_effect=forbidden),
            patch.object(tranche_d, "build_tranche_d_audit", side_effect=forbidden),
            patch.dict(tranche_f.TRANCHE_F_ADAPTERS, {key: lambda **kwargs: (_ for _ in ()).throw(forbidden) for key in tranche_f.TRANCHE_F_ADAPTERS}, clear=True),
            patch.dict(tranche_e.TRANCHE_E_ADAPTERS, {key: lambda **kwargs: (_ for _ in ()).throw(forbidden) for key in tranche_e.TRANCHE_E_ADAPTERS}, clear=True),
            patch.dict(tranche_d.TRANCHE_D_ADAPTERS, {key: lambda **kwargs: (_ for _ in ()).throw(forbidden) for key in tranche_d.TRANCHE_D_ADAPTERS}, clear=True),
        ):
            self.assertEqual(build_tranche_g_audit()["summary"]["tranche_g_resolved"], 2)

    def test_08_database_is_poisoned(self):
        forbidden = AssertionError("database used")
        with (
            patch("django.db.backends.utils.CursorWrapper.execute", side_effect=forbidden),
            patch("django.db.backends.utils.CursorWrapper.executemany", side_effect=forbidden),
        ):
            build_tranche_g_audit()

    def test_09_network_is_poisoned(self):
        forbidden = AssertionError("network used")
        with (
            patch.object(socket, "create_connection", side_effect=forbidden),
            patch.object(socket.socket, "connect", side_effect=forbidden),
        ):
            build_tranche_g_audit()

    def test_10_manifest_validates_before_adapter_execution(self):
        verified = set()
        expected = {item["physical_path"].resolve() for item in self.evidence_index.values()}
        real_sha = tranche_g.sha256_file
        class Reached(Exception):
            pass
        def record(path):
            digest = real_sha(path)
            if path.resolve() in expected:
                verified.add(path.resolve())
            return digest
        def stop(**kwargs):
            self.assertEqual(verified, expected)
            raise Reached
        with (
            patch.object(tranche_g, "sha256_file", side_effect=record),
            patch.object(tranche_g, "_lineage", return_value={}),
            patch.dict(TRANCHE_G_ADAPTERS, {M16E: stop, M16F: stop}, clear=True),
            self.assertRaises(Reached),
        ):
            build_tranche_g_audit()

    def test_11_missing_evidence_fails_closed(self):
        target = evidence_path(SOURCES[M16E]["report"], self.evidence_index).resolve()
        real_is_file = Path.is_file
        def missing(path):
            return False if path.resolve() == target else real_is_file(path)
        with patch.object(Path, "is_file", autospec=True, side_effect=missing), self.assertRaisesRegex(RuntimeError, "Unexpected or missing"):
            verify_evidence_bundle()

    def test_12_altered_evidence_fails_closed(self):
        target = evidence_path(SOURCES[M16F]["rows"], self.evidence_index).resolve()
        real_sha = tranche_g.sha256_file
        with patch.object(tranche_g, "sha256_file", side_effect=lambda path: "0" * 64 if path.resolve() == target else real_sha(path)), self.assertRaisesRegex(RuntimeError, "SHA-256 mismatch"):
            verify_evidence_bundle()

    def test_13_unexpected_evidence_fails_closed(self):
        root = (repo_root() / EVIDENCE_ROOT).resolve()
        extra = root / "unexpected.bin"
        real_rglob, real_is_file = Path.rglob, Path.is_file
        def rglob(path, pattern):
            found = list(real_rglob(path, pattern))
            return found + [extra] if path.resolve() == root else found
        def is_file(path):
            return True if path.resolve() == extra else real_is_file(path)
        with patch.object(Path, "rglob", autospec=True, side_effect=rglob), patch.object(Path, "is_file", autospec=True, side_effect=is_file), self.assertRaisesRegex(RuntimeError, "Unexpected or missing"):
            verify_evidence_bundle()

    def test_14_canonical_payload_is_deterministic(self):
        self.assertEqual(canonical_bytes(build_tranche_g_audit()), canonical_bytes(build_tranche_g_audit()))

    def test_15_wall_clock_does_not_change_payload(self):
        class First(RealDateTime):
            @classmethod
            def now(cls, tz=None):
                return cls.fromisoformat("2031-01-01T00:00:00+00:00")
        class Second(RealDateTime):
            @classmethod
            def now(cls, tz=None):
                return cls.fromisoformat("2041-01-01T00:00:00+00:00")
        with patch.object(tranche_g, "datetime", First):
            first = build_tranche_g_audit()
        with patch.object(tranche_g, "datetime", Second):
            second = build_tranche_g_audit()
        self.assertEqual(canonical_bytes(first), canonical_bytes(second))

    def test_16_m16e_exact_populations(self):
        populations = self.by_id[M16E]["metrics"]["populations"]
        self.assertEqual(populations["pre_cutoff_development"]["n"], 3565)
        self.assertEqual(populations["post_cutoff_seen_descriptive"]["n"], 1762)
        self.assertEqual(populations["all_overlap_descriptive"]["n"], 5327)

    def test_17_m16e_temporal_populations_stay_separate(self):
        populations = self.by_id[M16E]["metrics"]["populations"]
        self.assertNotEqual(populations["pre_cutoff_development"]["ordered_identity_sha256"], populations["post_cutoff_seen_descriptive"]["ordered_identity_sha256"])
        self.assertFalse(self.by_id[M16E]["metrics"]["temporal_guard"]["post_cutoff_is_prospective_holdout"])

    def test_18_m16f_target_n(self):
        self.assertEqual(self.by_id[M16F]["metrics"]["feasibility"]["total_target_n"], 6059)

    def test_19_m16f_feasible_infeasible_denominator(self):
        feasibility = self.by_id[M16F]["metrics"]["feasibility"]
        self.assertEqual((feasibility["feasible_n"], feasibility["infeasible_n"]), (3901, 2158))
        self.assertEqual(feasibility["success_denominator"], "ALL_TARGET_ROWS")

    def test_20_m16f_feasibility_rate_reconciles(self):
        feasibility = self.by_id[M16F]["metrics"]["feasibility"]
        self.assertAlmostEqual(feasibility["feasibility_rate"], 3901 / 6059, places=15)

    def test_21_probabilities_are_finite(self):
        for identifier in TRANCHE_G_IDS:
            rows = tranche_g.load_evidence_rows(SOURCES[identifier]["rows"], self.evidence_index)
            for row in rows:
                for key, value in row.items():
                    if any(token in key for token in ("_p_", "_yes", "_over_")) and value is not None:
                        self.assertTrue(math.isfinite(float(value)))

    def test_22_probabilities_are_bounded(self):
        for identifier in TRANCHE_G_IDS:
            rows = tranche_g.load_evidence_rows(SOURCES[identifier]["rows"], self.evidence_index)
            for row in rows:
                for key, value in row.items():
                    if any(token in key for token in ("_p_", "_yes", "_over_")) and value is not None:
                        self.assertGreaterEqual(value, 0.0)
                        self.assertLessEqual(value, 1.0)

    def test_23_distribution_mass_normalization(self):
        quality = self.by_id[M16F]["metrics"]["structural_quality"]
        self.assertLessEqual(quality["maximum_1x2_mass_gap"], quality["normalization_tolerance"])
        self.assertIn("MASS_EQUALS_ONE", quality["score_distribution_normalization"])

    def test_24_derived_market_coherence(self):
        for identifier in TRANCHE_G_IDS:
            quality = self.by_id[identifier]["metrics"]["structural_quality"]
            self.assertLessEqual(quality["maximum_joint_totals_probability_gap"], quality["normalization_tolerance"])
        self.assertLessEqual(self.by_id[M16F]["metrics"]["structural_quality"]["maximum_btts_reconstruction_gap"], 1e-10)

    def test_25_source_metrics_independently_reconcile(self):
        for identifier in TRANCHE_G_IDS:
            self.assertTrue(self.by_id[identifier]["metrics"]["reconciliation"]["source_metrics_independently_recomputed"])

    def test_26_comparator_population_identity_is_verified(self):
        for identifier in TRANCHE_G_IDS:
            for population in self.by_id[identifier]["metrics"]["populations"].values():
                for comparison in population["paired_comparisons"].values():
                    self.assertTrue(comparison["population_identity_verified"])

    def test_27_invalid_cross_model_pairing_is_prohibited(self):
        lineage = self.payload["lineage"]
        self.assertFalse(lineage["direct_paired_comparison_valid"])
        self.assertEqual(lineage["comparison_status"], "UNPAIRED_NON_IDENTICAL_FULL_POPULATIONS")

    def test_28_lineage_is_explicit(self):
        lineage = self.payload["lineage"]
        self.assertEqual(lineage["common_identity_n"], 3393)
        self.assertEqual(lineage["ordered_and_set_identity_sha256"], "4be3da2be5d9442ea19eeba2889265a23c82033b8064678da536298de0d89317")
        self.assertFalse(lineage["m16f_consumes_m16e_outputs"])

    def test_29_structural_and_predictive_metrics_are_distinct(self):
        for identifier in TRANCHE_G_IDS:
            metrics = self.by_id[identifier]["metrics"]
            self.assertIn("structural_quality", metrics)
            self.assertIn("predictive_quality", next(iter(metrics["populations"].values())))
        self.assertTrue(self.payload["scientific_guard"]["structural_and_predictive_metrics_separate"])

    def test_30_no_retrospective_threshold_winner_selection(self):
        contract = self.payload["tranche_g_contract"]
        self.assertFalse(contract["threshold_search"])
        self.assertFalse(contract["winner_selection"])
        self.assertFalse(self.payload["scientific_guard"]["retrospective_threshold_search_performed"])

    def test_31_negative_evidence_is_preserved(self):
        self.assertFalse(self.by_id[M16E]["historical_improvement_demonstrated"])
        self.assertFalse(self.by_id[M16F]["historical_improvement_demonstrated"])
        self.assertIn("worse", " ".join(self.by_id[M16F]["limitations"]).lower())

    def test_32_original_source_directories_are_not_runtime_dependencies(self):
        original_builtins_open, original_io_open = builtins.open, io.open
        with patch("builtins.open", wraps=original_builtins_open) as builtins_open, patch("io.open", wraps=original_io_open) as io_open:
            build_tranche_g_audit()
        opened = [str(call.args[0]) for mocked in (builtins_open, io_open) for call in mocked.call_args_list if call.args]
        forbidden = tuple(str(repo_root() / Path(path).parent) for config in SOURCES.values() for path in config.values())
        self.assertFalse([path for path in opened if any(path.startswith(root) for root in forbidden)])

    def test_33_manifest_inventory_is_exact(self):
        self.assertEqual(self.manifest["evidence_count"], 4)
        self.assertEqual(self.manifest["total_bytes"], EXPECTED_EVIDENCE_BYTES)
        self.assertEqual(sum(item["size_bytes"] for item in self.manifest["files"]), EXPECTED_EVIDENCE_BYTES)

    def test_34_backlog_is_derived_and_exactly_seven(self):
        frozen = json.loads((repo_root() / TRANCHE_F_PATH).read_text(encoding="utf-8"))
        expected = sorted(set(frozen["adapter_backlog"]) - TRANCHE_G_IDS)
        self.assertEqual(self.payload["adapter_backlog"], expected)
        self.assertEqual(len(expected), 7)

    def test_35_management_command_is_zero_db_zero_network(self):
        forbidden = AssertionError("external work")
        with TemporaryDirectory() as temporary:
            output_root = Path(temporary) / "pass_b2_typed_tranche_g"
            with (
                patch.object(tranche_g, "OUTPUT_ROOT", output_root),
                patch("django.db.backends.utils.CursorWrapper.execute", side_effect=forbidden),
                patch("django.db.backends.utils.CursorWrapper.executemany", side_effect=forbidden),
                patch.object(socket, "create_connection", side_effect=forbidden),
            ):
                call_command("audit_magicscore_model_performance_typed_tranche_g", stdout=io.StringIO())
            self.assertEqual({path.name for path in output_root.iterdir()}, {"typed_adapter_backlog.json", "typed_performance.json", "typed_performance.txt"})

    def test_36_manifest_schema_mismatch_fails_closed(self):
        real_load = tranche_g._load_json
        def wrong(path, label):
            payload = real_load(path, label)
            if path.resolve() == (repo_root() / EVIDENCE_MANIFEST_PATH).resolve():
                payload["schema_version"] = "wrong"
            return payload
        with patch.object(tranche_g, "_load_json", side_effect=wrong), self.assertRaisesRegex(RuntimeError, "schema_version mismatch"):
            verify_evidence_bundle()
