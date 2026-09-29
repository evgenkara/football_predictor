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
from predictions.services import full_model_audit_performance_typed_tranche_h as tranche_h
from predictions.services.full_model_audit_performance_typed import TYPED_READY
from predictions.services.full_model_audit_performance_typed_tranche_h import (
    EVIDENCE_MANIFEST_PATH,
    EVIDENCE_ROOT,
    EXPECTED_EVIDENCE_BYTES,
    M17_V1,
    M17_V2,
    PREDECESSOR_SHA256,
    SOURCES,
    TRANCHE_G_PATH,
    TRANCHE_H_ADAPTERS,
    TRANCHE_H_IDS,
    build_tranche_h_audit,
    canonical_bytes,
    evidence_path,
    repo_root,
    sha256_file,
    verify_evidence_bundle,
)


def _keys_recursive(value):
    if isinstance(value, dict):
        for key, child in value.items():
            yield key
            yield from _keys_recursive(child)
    elif isinstance(value, list):
        for child in value:
            yield from _keys_recursive(child)


class FullModelAuditTypedPerformanceTrancheHTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.manifest, cls.evidence_index, cls.selection = verify_evidence_bundle()
        cls.payload = build_tranche_h_audit()
        cls.by_id = {row["analysis_unit_id"]: row for row in cls.payload["units"]}
        cls.v1 = cls.by_id[M17_V1]
        cls.v2 = cls.by_id[M17_V2]

    def test_01_exact_target_ids(self):
        self.assertEqual(TRANCHE_H_IDS, {M17_V1, M17_V2})
        self.assertEqual(set(TRANCHE_H_ADAPTERS), TRANCHE_H_IDS)

    def test_02_both_resolve_typed_ready(self):
        self.assertTrue(all(self.by_id[item]["state"] == TYPED_READY for item in TRANCHE_H_IDS))

    def test_03_evidence_scope_is_explicit(self):
        self.assertTrue(all(self.by_id[item]["evidence_scope"] == "HISTORICAL_META_VALIDATION" for item in TRANCHE_H_IDS))

    def test_04_validation_flags_are_truthful(self):
        for item in TRANCHE_H_IDS:
            self.assertIs(self.by_id[item]["prospective_validated"], False)
            self.assertIs(self.by_id[item]["product_validated"], False)

    def test_05_predecessor_g_sha_is_verified(self):
        self.assertEqual(sha256_file(repo_root() / TRANCHE_G_PATH), PREDECESSOR_SHA256)
        self.assertEqual(self.payload["input_contract"]["tranche_g_sha256"], PREDECESSOR_SHA256)

    def test_06_all_50_non_h_predecessors_are_exact(self):
        frozen = json.loads((repo_root() / TRANCHE_G_PATH).read_text(encoding="utf-8"))
        frozen_by_id = {row["analysis_unit_id"]: row for row in frozen["units"]}
        carried = [row for row in self.payload["units"] if row["analysis_unit_id"] not in TRANCHE_H_IDS]
        self.assertEqual(len(carried), 50)
        for row in carried:
            self.assertEqual(row, frozen_by_id[row["analysis_unit_id"]])

    def test_07_g_f_e_d_adapters_are_never_executed(self):
        forbidden = AssertionError("earlier adapter executed")
        with (
            patch.object(tranche_g, "build_tranche_g_audit", side_effect=forbidden),
            patch.object(tranche_f, "build_tranche_f_audit", side_effect=forbidden),
            patch.object(tranche_e, "build_tranche_e_audit", side_effect=forbidden),
            patch.object(tranche_d, "build_tranche_d_audit", side_effect=forbidden),
            patch.dict(tranche_g.TRANCHE_G_ADAPTERS, {key: lambda **kwargs: (_ for _ in ()).throw(forbidden) for key in tranche_g.TRANCHE_G_ADAPTERS}, clear=True),
            patch.dict(tranche_f.TRANCHE_F_ADAPTERS, {key: lambda **kwargs: (_ for _ in ()).throw(forbidden) for key in tranche_f.TRANCHE_F_ADAPTERS}, clear=True),
            patch.dict(tranche_e.TRANCHE_E_ADAPTERS, {key: lambda **kwargs: (_ for _ in ()).throw(forbidden) for key in tranche_e.TRANCHE_E_ADAPTERS}, clear=True),
            patch.dict(tranche_d.TRANCHE_D_ADAPTERS, {key: lambda **kwargs: (_ for _ in ()).throw(forbidden) for key in tranche_d.TRANCHE_D_ADAPTERS}, clear=True),
        ):
            self.assertEqual(build_tranche_h_audit()["summary"]["tranche_h_resolved"], 2)

    def test_08_database_is_poisoned(self):
        forbidden = AssertionError("database used")
        with (
            patch("django.db.backends.utils.CursorWrapper.execute", side_effect=forbidden),
            patch("django.db.backends.utils.CursorWrapper.executemany", side_effect=forbidden),
        ):
            build_tranche_h_audit()

    def test_09_network_is_poisoned(self):
        forbidden = AssertionError("network used")
        with (
            patch.object(socket, "create_connection", side_effect=forbidden),
            patch.object(socket.socket, "connect", side_effect=forbidden),
        ):
            build_tranche_h_audit()

    def test_10_manifest_validates_before_adapter_execution(self):
        verified = set()
        expected = {item["physical_path"].resolve() for item in self.evidence_index.values()}
        real_sha = tranche_h.sha256_file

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
            patch.object(tranche_h, "sha256_file", side_effect=record),
            patch.dict(TRANCHE_H_ADAPTERS, {M17_V1: stop, M17_V2: stop}, clear=True),
            self.assertRaises(Reached),
        ):
            build_tranche_h_audit()

    def test_11_missing_evidence_fails_closed(self):
        target = evidence_path(SOURCES[M17_V1]["report"], self.evidence_index).resolve()
        real_is_file = Path.is_file

        def missing(path):
            return False if path.resolve() == target else real_is_file(path)

        with patch.object(Path, "is_file", autospec=True, side_effect=missing), self.assertRaisesRegex(RuntimeError, "Unexpected or missing"):
            verify_evidence_bundle()

    def test_12_tampered_evidence_fails_closed(self):
        target = evidence_path(SOURCES[M17_V2]["rows"], self.evidence_index).resolve()
        real_sha = tranche_h.sha256_file
        with patch.object(tranche_h, "sha256_file", side_effect=lambda path: "0" * 64 if path.resolve() == target else real_sha(path)), self.assertRaisesRegex(RuntimeError, "SHA-256 mismatch"):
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
        self.assertEqual(canonical_bytes(build_tranche_h_audit()), canonical_bytes(build_tranche_h_audit()))

    def test_15_wall_clock_does_not_change_payload(self):
        class First(RealDateTime):
            @classmethod
            def now(cls, tz=None):
                return cls.fromisoformat("2031-01-01T00:00:00+00:00")

        class Second(RealDateTime):
            @classmethod
            def now(cls, tz=None):
                return cls.fromisoformat("2041-01-01T00:00:00+00:00")

        with patch.object(tranche_h, "datetime", First):
            first = build_tranche_h_audit()
        with patch.object(tranche_h, "datetime", Second):
            second = build_tranche_h_audit()
        self.assertEqual(canonical_bytes(first), canonical_bytes(second))

    def test_16_v1_controller_semantics(self):
        self.assertEqual(self.v1["controller_role"], "CANDIDATE_CORRECTNESS_PROBABILITY_SCORER_USED_FOR_CROSS_MARKET_RERANKING")
        self.assertIn("Probability", self.v1["controller_output"])

    def test_17_v1_validation_population_identity(self):
        population = self.v1["validation_population"]
        self.assertEqual(population["n"], 25115)
        self.assertEqual(population["matches"], 5655)
        self.assertEqual(population["ordered_identity_sha256"], "ad99d92647d44280fed293be6f76043875e93d6f94f5a272e79fcf2fe0188c36")

    def test_18_v1_archive_holdout_identity(self):
        population = self.v1["archive_holdout_population"]
        self.assertEqual(population["n"], 12590)
        self.assertTrue(population["untouched_for_model_fit"])
        self.assertFalse(population["prospective"])

    def test_19_train_validation_overlap_checked(self):
        self.assertEqual(self.v1["metrics"]["leakage_audit"]["train_validation_identity_overlap_n"], 0)

    def test_20_validation_holdout_overlap_checked(self):
        self.assertEqual(self.v1["metrics"]["leakage_audit"]["validation_holdout_identity_overlap_n"], 0)
        self.assertEqual(self.v2["metrics"]["leakage_audit"]["validation_holdout_identity_overlap_n"], 0)

    def test_21_no_outcome_derived_feature_in_input_contract(self):
        inputs = set(self.v1["controller_inputs"]["numeric"]) | set(self.v1["controller_inputs"]["categorical"])
        self.assertFalse(inputs & tranche_h.FORBIDDEN_FEATURES)

    def test_22_market_timestamp_safety_is_truthful(self):
        for unit in (self.v1, self.v2):
            leakage = unit["metrics"]["leakage_audit"]
            self.assertFalse(leakage["exact_market_lead_time_verified"])
            self.assertIn("UNAVAILABLE", leakage["market_timestamp_safety"])

    def test_23_v1_source_metrics_reconcile(self):
        self.assertTrue(self.v1["metrics"]["reconciliation"]["source_metrics_independently_recomputed"])
        self.assertAlmostEqual(self.v1["metrics"]["probability_quality"]["VALIDATION"]["M17B_LOGIT"]["log_loss"], 0.6170302808679914, places=12)

    def test_24_v1_holdout_metrics_reconcile_separately(self):
        validation = self.v1["metrics"]["probability_quality"]["VALIDATION"]["M17B_LOGIT"]
        holdout = self.v1["metrics"]["probability_quality"]["ARCHIVE_HOLDOUT"]["M17B_LOGIT"]
        self.assertEqual((validation["n"], holdout["n"]), (25115, 12590))
        self.assertNotEqual(validation["log_loss"], holdout["log_loss"])

    def test_25_v2_phase_populations_remain_separate(self):
        phases = self.v2["metrics"]["phases"]
        self.assertEqual(set(phases), {"PHASE_1_IMMUTABLE_BASELINE", "PHASE_2_RESIDUAL_EVALUATION"})
        self.assertTrue(self.v2["metrics"]["reconciliation"]["phase_populations_kept_separate"])

    def test_26_v2_paired_market_identity(self):
        for split in tranche_h.EVALUATION_SPLITS:
            comparison = self.v2["metrics"]["paired_market_comparisons"][split]["M17R_LOGIT"]
            self.assertTrue(comparison["population_identity_verified"])
            self.assertEqual(comparison["common_identity_sha256"], self.v2["metrics"]["phases"]["PHASE_2_RESIDUAL_EVALUATION"]["population"][split]["ordered_identity_sha256"])

    def test_27_v2_metrics_independently_reconcile(self):
        self.assertTrue(self.v2["metrics"]["reconciliation"]["source_metrics_independently_recomputed"])
        quality = self.v2["metrics"]["probability_quality"]
        self.assertAlmostEqual(quality["VALIDATION"]["M17R_LOGIT"]["brier"], 0.21428046645092283, places=12)
        self.assertAlmostEqual(quality["ARCHIVE_HOLDOUT"]["M17R_LOGIT"]["log_loss"], 0.6189033867420539, places=12)

    def test_28_roi_incomplete_is_enforced(self):
        for unit in (self.v1, self.v2):
            safety = unit["metrics"]["odds_safety"]
            self.assertFalse(safety["roi_complete"])
            self.assertFalse(safety["roi_emitted"])

    def test_29_complete_roi_requires_every_guard(self):
        for unit in (self.v1, self.v2):
            safety = unit["metrics"]["odds_safety"]
            eligible = all((
                safety["row_odds_present_and_valid"],
                safety["settlement_labels_complete"],
                not safety["silent_row_dropping_detected"],
                safety["void_handling_explicit"],
                safety["exact_odds_capture_time_available"],
            ))
            self.assertEqual(safety["roi_complete"], eligible)
            self.assertNotIn("roi", set(_keys_recursive(unit["metrics"])))

    def test_30_controller_arms_are_separately_accounted(self):
        self.assertEqual(set(self.v1["metrics"]["controller_arms"]), {"M17B_LOGIT", "M17C_HGB"})
        self.assertEqual(set(self.v2["metrics"]["controller_arms"]), {"M17R_LOGIT"})

    def test_31_abstention_and_coverage_semantics(self):
        diagnostics = self.v2["metrics"]["abstention_diagnostics"]
        for models in diagnostics.values():
            for policies in models.values():
                for item in policies.values():
                    self.assertEqual(item["abstained"], item["candidates"] - item["selected"])
                    self.assertAlmostEqual(item["coverage"] + item["abstention_rate"], 1.0)

    def test_32_threshold_provenance_is_classified(self):
        self.assertEqual(self.v1["threshold_provenance"], "UNKNOWN_ORIGIN")
        self.assertEqual(self.v2["threshold_provenance"], "UNKNOWN_ORIGIN")
        self.assertEqual(self.v2["selection_policy_status"], "RETROSPECTIVE_DESCRIPTIVE")

    def test_33_no_retrospective_winner_selection_logic(self):
        contract = self.payload["tranche_h_contract"]
        self.assertFalse(contract["threshold_search"])
        self.assertFalse(contract["winner_selection"])
        self.assertFalse(self.payload["scientific_guard"]["retrospective_winner_selection_detected"])

    def test_34_v1_v2_direct_comparison_is_valid_only_on_identical_rows(self):
        lineage = self.payload["lineage"]
        self.assertTrue(lineage["direct_paired_comparison_valid"])
        self.assertEqual((lineage["common_identity_n"], lineage["v1_only_n"], lineage["v2_only_n"]), (89109, 0, 0))
        self.assertTrue(lineage["same_target"] and lineage["same_cutoff"] and lineage["same_market_comparator"])

    def test_35_negative_evidence_is_explicit(self):
        self.assertFalse(self.v1["historical_improvement_demonstrated"])
        self.assertFalse(self.v2["historical_improvement_demonstrated"])
        self.assertTrue(self.v2["result_direction"].startswith("NEGATIVE"))
        self.assertFalse(self.payload["lineage"]["market_superiority_demonstrated"])

    def test_36_original_untracked_sources_are_not_runtime_dependencies(self):
        original_builtins_open, original_io_open = builtins.open, io.open
        with patch("builtins.open", wraps=original_builtins_open) as builtins_open, patch("io.open", wraps=original_io_open) as io_open:
            build_tranche_h_audit()
        opened = [str(call.args[0]) for mocked in (builtins_open, io_open) for call in mocked.call_args_list if call.args]
        forbidden = tuple(str(repo_root() / Path(path).parent) for config in SOURCES.values() for path in config.values())
        self.assertFalse([path for path in opened if any(path.startswith(root) for root in forbidden)])

    def test_37_manifest_inventory_is_exact(self):
        self.assertEqual(self.manifest["evidence_count"], 8)
        self.assertEqual(self.manifest["total_bytes"], EXPECTED_EVIDENCE_BYTES)
        self.assertEqual(sum(item["size_bytes"] for item in self.manifest["files"]), EXPECTED_EVIDENCE_BYTES)

    def test_38_backlog_is_derived_and_exactly_five(self):
        frozen = json.loads((repo_root() / TRANCHE_G_PATH).read_text(encoding="utf-8"))
        expected = sorted(set(frozen["adapter_backlog"]) - TRANCHE_H_IDS)
        self.assertEqual(self.payload["adapter_backlog"], expected)
        self.assertEqual(len(expected), 5)

    def test_39_management_command_is_zero_db_zero_network(self):
        forbidden = AssertionError("external work")
        with TemporaryDirectory() as temporary:
            output_root = Path(temporary) / "pass_b2_typed_tranche_h"
            with (
                patch.object(tranche_h, "OUTPUT_ROOT", output_root),
                patch("django.db.backends.utils.CursorWrapper.execute", side_effect=forbidden),
                patch("django.db.backends.utils.CursorWrapper.executemany", side_effect=forbidden),
                patch.object(socket, "create_connection", side_effect=forbidden),
            ):
                call_command("audit_magicscore_model_performance_typed_tranche_h", stdout=io.StringIO())
            self.assertEqual({path.name for path in output_root.iterdir()}, {"typed_adapter_backlog.json", "typed_performance.json", "typed_performance.txt"})

    def test_40_manifest_schema_mismatch_fails_closed(self):
        real_load = tranche_h._load_json

        def wrong(path, label):
            payload = real_load(path, label)
            if path.resolve() == (repo_root() / EVIDENCE_MANIFEST_PATH).resolve():
                payload["schema_version"] = "wrong"
            return payload

        with patch.object(tranche_h, "_load_json", side_effect=wrong), self.assertRaisesRegex(RuntimeError, "schema_version mismatch"):
            verify_evidence_bundle()

    def test_41_v2_architecture_and_lineage_are_explicit(self):
        self.assertIn("logit(market_probability)", self.v2["architecture_change_from_v1"])
        self.assertEqual(self.payload["lineage"]["relationship"], "DIRECT_SUCCESSOR_ON_IDENTICAL_PHASE_1_ROWS")
        self.assertTrue(self.payload["lineage"]["evolutionary_probability_quality_improvement_demonstrated"])
        self.assertFalse(self.payload["lineage"]["evolutionary_decision_quality_improvement_demonstrated"])

    def test_42_market_comparison_direction_is_signed_model_minus_market(self):
        comparisons = self.v2["metrics"]["paired_market_comparisons"]
        self.assertGreater(comparisons["VALIDATION"]["M17R_LOGIT"]["log_loss_delta_model_minus_market"], 0)
        self.assertLess(comparisons["ARCHIVE_HOLDOUT"]["M17R_LOGIT"]["log_loss_delta_model_minus_market"], 0)

    def test_43_archive_holdout_was_not_used_for_fit(self):
        for unit in (self.v1, self.v2):
            self.assertTrue(unit["archive_holdout_population"]["untouched_for_model_fit"])
            self.assertEqual(unit["metrics"]["leakage_audit"]["meta_fit_splits"], ["TRAIN"])

    def test_44_complete_manifest_inventory_metadata(self):
        required = {
            "schema", "row_count", "population", "time_period", "cutoff",
            "target_semantics", "controller_output_semantics", "source_model_inputs",
            "market_comparator_semantics", "odds_availability", "identity_fields",
            "outcomes_available_at_decision",
        }
        for entry in self.manifest["files"]:
            self.assertTrue(required <= set(entry))
            self.assertIs(entry["outcomes_available_at_decision"], False)
