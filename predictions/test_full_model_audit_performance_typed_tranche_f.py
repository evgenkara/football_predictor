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
from predictions.services.full_model_audit_performance_typed import TYPED_READY
from predictions.services.full_model_audit_performance_typed_tranche_f import (
    EVIDENCE_MANIFEST_PATH,
    EVIDENCE_ROOT,
    EXPECTED_EVIDENCE_BYTES,
    M10,
    M7,
    PREDECESSOR_SHA256,
    SOURCES,
    TARGET_SELECTION_PATH,
    TRANCHE_E_PATH,
    TRANCHE_F_ADAPTERS,
    TRANCHE_F_IDS,
    _threshold_rows,
    adapt_m10,
    adapt_m7,
    build_tranche_f_audit,
    canonical_bytes,
    evidence_path,
    repo_root,
    sha256_file,
    verify_evidence_bundle,
)


class FullModelAuditTypedPerformanceTrancheFTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.manifest, cls.evidence_index, cls.selection = verify_evidence_bundle()
        cls.payload = build_tranche_f_audit()
        cls.by_id = {row["analysis_unit_id"]: row for row in cls.payload["units"]}

    def test_exact_target_set_is_m7_and_m10(self):
        self.assertEqual(TRANCHE_F_IDS, {M7, M10})
        self.assertEqual(set(TRANCHE_F_ADAPTERS), TRANCHE_F_IDS)
        self.assertEqual(
            set(self.payload["tranche_f_contract"]["requested_units"]),
            TRANCHE_F_IDS,
        )

    def test_both_targets_resolve_typed_ready(self):
        for identifier in TRANCHE_F_IDS:
            self.assertEqual(self.by_id[identifier]["state"], TYPED_READY)

    def test_historical_scope_and_validation_flags_are_explicit(self):
        for identifier in TRANCHE_F_IDS:
            row = self.by_id[identifier]
            self.assertEqual(row["evidence_scope"], "HISTORICAL_TIME_HELD")
            self.assertIs(row["prospective_validated"], False)
            self.assertIs(row["product_validated"], False)

    def test_predecessor_e_sha_is_verified(self):
        self.assertEqual(sha256_file(repo_root() / TRANCHE_E_PATH), PREDECESSOR_SHA256)
        self.assertEqual(
            self.payload["input_contract"]["tranche_e_sha256"], PREDECESSOR_SHA256
        )

    def test_all_50_non_f_rows_are_exact_dictionary_copies(self):
        frozen = json.loads((repo_root() / TRANCHE_E_PATH).read_text(encoding="utf-8"))
        frozen_by_id = {row["analysis_unit_id"]: row for row in frozen["units"]}
        carried = 0
        for row in self.payload["units"]:
            identifier = row["analysis_unit_id"]
            if identifier not in TRANCHE_F_IDS:
                self.assertEqual(row, frozen_by_id[identifier], identifier)
                carried += 1
        self.assertEqual(carried, 50)

    def test_earlier_adapters_are_never_executed(self):
        forbidden = AssertionError("Tranche F executed an earlier adapter")
        poisoned_d = {
            identifier: lambda **kwargs: (_ for _ in ()).throw(forbidden)
            for identifier in tranche_d.TRANCHE_D_ADAPTERS
        }
        poisoned_e = {
            identifier: lambda **kwargs: (_ for _ in ()).throw(forbidden)
            for identifier in tranche_e.TRANCHE_E_ADAPTERS
        }
        with (
            patch.object(tranche_d, "build_tranche_d_audit", side_effect=forbidden),
            patch.object(tranche_e, "build_tranche_e_audit", side_effect=forbidden),
            patch.dict(tranche_d.TRANCHE_D_ADAPTERS, poisoned_d, clear=True),
            patch.dict(tranche_e.TRANCHE_E_ADAPTERS, poisoned_e, clear=True),
        ):
            payload = build_tranche_f_audit()
        self.assertEqual(payload["summary"]["tranche_f_resolved"], 2)

    def test_build_never_invokes_database_execute_or_executemany(self):
        forbidden = AssertionError("Tranche F attempted database work")
        with (
            patch("django.db.backends.utils.CursorWrapper.execute", side_effect=forbidden),
            patch("django.db.backends.utils.CursorWrapper.executemany", side_effect=forbidden),
        ):
            build_tranche_f_audit()

    def test_build_never_uses_network(self):
        forbidden = AssertionError("Tranche F attempted network work")
        with (
            patch.object(socket, "create_connection", side_effect=forbidden),
            patch.object(socket.socket, "connect", side_effect=forbidden),
        ):
            build_tranche_f_audit()

    def test_entire_manifest_validates_before_first_adapter(self):
        verified = set()
        expected = {
            item["physical_path"].resolve() for item in self.evidence_index.values()
        }
        real_sha = tranche_f.sha256_file

        class AdapterReached(Exception):
            pass

        def recording_sha(path):
            digest = real_sha(path)
            if path.resolve() in expected:
                verified.add(path.resolve())
            return digest

        def stop(**kwargs):
            self.assertEqual(verified, expected)
            raise AdapterReached

        with (
            patch.object(tranche_f, "sha256_file", side_effect=recording_sha),
            patch.object(tranche_f, "_cross_model_identity", return_value={
                "identity_sha256": "unused", "common_n": 506
            }),
            patch.dict(tranche_f.TRANCHE_F_ADAPTERS, {M7: stop, M10: stop}, clear=True),
            self.assertRaises(AdapterReached),
        ):
            build_tranche_f_audit()

    def test_missing_evidence_fails_closed_before_adapter(self):
        target = evidence_path(SOURCES[M7]["report"], self.evidence_index).resolve()
        real_is_file = Path.is_file

        def missing(path):
            return False if path.resolve() == target else real_is_file(path)

        with (
            patch.object(Path, "is_file", autospec=True, side_effect=missing),
            patch.object(tranche_f, "adapt_m7") as adapter,
            self.assertRaisesRegex(RuntimeError, "Unexpected or missing Tranche F evidence file"),
        ):
            build_tranche_f_audit()
        adapter.assert_not_called()

    def test_altered_evidence_fails_closed_before_adapter(self):
        target = evidence_path(SOURCES[M10]["rows"], self.evidence_index).resolve()
        real_sha = tranche_f.sha256_file

        def altered(path):
            return "0" * 64 if path.resolve() == target else real_sha(path)

        with (
            patch.object(tranche_f, "sha256_file", side_effect=altered),
            patch.object(tranche_f, "adapt_m10") as adapter,
            self.assertRaisesRegex(RuntimeError, "SHA-256 mismatch"),
        ):
            build_tranche_f_audit()
        adapter.assert_not_called()

    def test_unexpected_evidence_fails_closed(self):
        evidence_root = (repo_root() / EVIDENCE_ROOT).resolve()
        extra = evidence_root / "unexpected.bin"
        real_rglob = Path.rglob
        real_is_file = Path.is_file

        def rglob(path, pattern):
            found = list(real_rglob(path, pattern))
            if path.resolve() == evidence_root:
                found.append(extra)
            return found

        def is_file(path):
            return True if path.resolve() == extra else real_is_file(path)

        with (
            patch.object(Path, "rglob", autospec=True, side_effect=rglob),
            patch.object(Path, "is_file", autospec=True, side_effect=is_file),
            self.assertRaisesRegex(RuntimeError, "Unexpected or missing Tranche F evidence file"),
        ):
            verify_evidence_bundle()

    def test_manifest_schema_mismatch_fails_closed(self):
        real_load = tranche_f._load_json

        def wrong_schema(path, label):
            payload = real_load(path, label)
            if path.resolve() == (repo_root() / EVIDENCE_MANIFEST_PATH).resolve():
                payload["schema_version"] = "wrong"
            return payload

        with (
            patch.object(tranche_f, "_load_json", side_effect=wrong_schema),
            self.assertRaisesRegex(RuntimeError, "schema_version mismatch"),
        ):
            verify_evidence_bundle()

    def test_canonical_build_is_deterministic(self):
        self.assertEqual(
            canonical_bytes(build_tranche_f_audit()),
            canonical_bytes(build_tranche_f_audit()),
        )

    def test_different_wall_clocks_produce_identical_payload(self):
        class FirstClock(RealDateTime):
            @classmethod
            def now(cls, tz=None):
                return cls.fromisoformat("2031-01-01T00:00:00+00:00")

        class SecondClock(RealDateTime):
            @classmethod
            def now(cls, tz=None):
                return cls.fromisoformat("2041-01-01T00:00:00+00:00")

        with patch.object(tranche_f, "datetime", FirstClock):
            first = build_tranche_f_audit()
        with patch.object(tranche_f, "datetime", SecondClock):
            second = build_tranche_f_audit()
        self.assertEqual(canonical_bytes(first), canonical_bytes(second))

    def test_m7_population_identities_are_distinct_and_explicit(self):
        populations = self.by_id[M7]["metrics"]["populations"]
        self.assertEqual(populations["universal"]["n"], 1852)
        self.assertEqual(populations["rich"]["n"], 506)
        self.assertNotEqual(
            populations["universal"]["identity_sha256"],
            populations["rich"]["identity_sha256"],
        )

    def test_m10_and_m7_rich_population_identity_is_proved(self):
        cross = self.payload["cross_model_comparison"]
        self.assertTrue(cross["paired_comparison_valid"])
        self.assertTrue(cross["ordered_identity_equal"])
        self.assertTrue(cross["labels_exact"])
        self.assertEqual(cross["common_n"], 506)
        self.assertEqual(
            cross["identity_sha256"],
            self.by_id[M10]["metrics"]["population"]["identity_sha256"],
        )

    def test_paired_claim_fails_when_identity_does_not_permit_it(self):
        invalid = dict(self.payload["cross_model_comparison"])
        invalid["identity_sha256"] = "0" * 64
        with (
            patch.object(tranche_f, "_cross_model_identity", return_value=invalid),
            self.assertRaisesRegex(RuntimeError, "Cross-model output identity mismatch"),
        ):
            build_tranche_f_audit()

    def test_all_emitted_probabilities_are_finite_and_bounded(self):
        manifest, index, _ = verify_evidence_bundle()
        del manifest
        for identifier, fields in (
            (M7, ("market_probability", "m7u_probability", "m7r_probability")),
            (M10, ("market_probability", "m7r_probability", "m10r_probability")),
        ):
            rows = tranche_f.load_evidence_rows(SOURCES[identifier]["rows"], index)
            for row in rows:
                for field in fields:
                    value = row.get(field)
                    if value is None:
                        continue
                    self.assertTrue(math.isfinite(value))
                    self.assertGreaterEqual(value, 0.0)
                    self.assertLessEqual(value, 1.0)

    def test_outcome_semantics_are_verified_not_inferred_from_hit(self):
        for identifier in TRANCHE_F_IDS:
            semantics = self.by_id[identifier]["metrics"]["target_semantics"]
            self.assertTrue(semantics["verified_on_all_rows"])
            self.assertEqual(semantics["candidate_mapping"], {"0": "H", "1": "D", "2": "A"})

    def test_market_probability_semantics_and_timing_limit_are_explicit(self):
        for identifier in TRANCHE_F_IDS:
            semantics = self.by_id[identifier]["metrics"]["market_probability_semantics"]
            self.assertEqual(
                semantics["definition"], "NORMALIZED_THREE_WAY_NO_VIG_FROM_CLOSE_ODDS"
            )
            self.assertTrue(semantics["same_candidate_row"])
            self.assertIn("snapshot_captured_at", semantics["timing_limitation"])

    def test_source_summaries_reconcile_with_independent_rows(self):
        m7 = self.by_id[M7]["metrics"]["reconciliation"]
        m10 = self.by_id[M10]["metrics"]["reconciliation"]
        self.assertTrue(m7["all_emitted_source_summary_metrics_reconciled"])
        self.assertTrue(m10["all_source_probability_summaries_reconciled"])
        self.assertTrue(m10["all_paired_deltas_reconciled"])
        self.assertTrue(m10["all_residual_bands_reconciled"])

    def test_every_historical_threshold_is_retrospective_descriptive(self):
        m7_populations = self.by_id[M7]["metrics"]["populations"].values()
        threshold_rows = [
            item
            for population in m7_populations
            for item in population["selective_performance"]
        ]
        threshold_rows.extend(
            item
            for model in self.by_id[M10]["metrics"]["selective_performance"].values()
            for item in model
        )
        self.assertEqual(len(threshold_rows), 16)
        for item in threshold_rows:
            self.assertEqual(item["threshold_provenance"], "RETROSPECTIVE_DESCRIPTIVE")
            self.assertTrue(item["exploratory_only"])

    def test_no_retrospective_winner_selection_contract(self):
        contract = self.payload["tranche_f_contract"]
        self.assertIs(contract["winner_selection"], False)
        self.assertIs(contract["threshold_search"], False)
        for identifier in TRANCHE_F_IDS:
            guard = self.by_id[identifier]["metrics"]["threshold_guard"]
            self.assertIs(guard["winner_selected"], False)
            self.assertIs(guard["all_source_thresholds_preserved"], True)

    def test_incomplete_odds_cannot_produce_complete_roi(self):
        rows = [
            {
                "match_id": 1,
                "kickoff": "2026-09-15T00:00:00+00:00",
                "outcome_key": "H",
                "probability": 0.6,
                "hit": True,
                "odds": None,
            }
        ]
        source = {
            f"{threshold:.2f}": {
                "n": 0,
                "hit_rate": None,
                "average_odds": None,
                "mean_probability": None,
                "mean_predicted_ev": None,
                "profit_units": 0.0,
                "roi": None,
            }
            for threshold in tranche_f.THRESHOLDS
        }
        with self.assertRaises(RuntimeError):
            _threshold_rows(rows, "probability", "hit", source)

    def test_complete_roi_reconciles_for_every_source_threshold(self):
        collections = [
            self.by_id[M7]["metrics"]["populations"]["universal"]["selective_performance"],
            self.by_id[M7]["metrics"]["populations"]["rich"]["selective_performance"],
            *self.by_id[M10]["metrics"]["selective_performance"].values(),
        ]
        for collection in collections:
            for item in collection:
                contract = item["roi_contract"]
                self.assertTrue(contract["complete"])
                self.assertEqual(contract["selected_rows"], contract["valid_decimal_odds"])
                self.assertEqual(contract["silently_dropped_rows"], 0)
                if item["n"]:
                    self.assertAlmostEqual(item["roi"], item["profit_units"] / item["n"])
                else:
                    self.assertIsNone(item["roi"])

    def test_small_n_threshold_evidence_remains_marked(self):
        m7u = self.by_id[M7]["metrics"]["populations"]["universal"]["selective_performance"]
        self.assertTrue(all(item["small_n"] for item in m7u))
        m10 = self.by_id[M10]["metrics"]["selective_performance"]["M10R"]
        self.assertTrue(next(item for item in m10 if item["threshold"] == 0.10)["small_n"])

    def test_original_worktree_evidence_directories_are_not_runtime_dependencies(self):
        original_builtins_open = builtins.open
        original_io_open = io.open
        with (
            patch("builtins.open", wraps=original_builtins_open) as builtins_open,
            patch("io.open", wraps=original_io_open) as io_open,
        ):
            build_tranche_f_audit()
        opened = []
        for mocked_open in (builtins_open, io_open):
            for call in mocked_open.call_args_list:
                if call.args:
                    opened.append(str(call.args[0]))
        forbidden = tuple(
            str(repo_root() / Path(path).parent)
            for config in SOURCES.values()
            for path in config.values()
        )
        self.assertFalse(
            [path for path in opened if any(path.startswith(root) for root in forbidden)]
        )

    def test_manifest_inventory_and_bytes_are_exact(self):
        self.assertEqual(self.manifest["evidence_count"], 8)
        self.assertEqual(self.manifest["total_bytes"], EXPECTED_EVIDENCE_BYTES)
        self.assertEqual(
            sum(item["size_bytes"] for item in self.manifest["files"]),
            EXPECTED_EVIDENCE_BYTES,
        )
        selected = {
            path
            for item in self.selection["evidence_feasibility"]
            if item.get("analysis_unit_id") in TRANCHE_F_IDS
            for path in item["artifact_paths"]
        }
        self.assertEqual(set(self.evidence_index), selected)

    def test_m10_is_a_market_residual_model_not_a_threshold_list(self):
        semantics = self.by_id[M10]["metrics"]["residual_semantics"]
        self.assertEqual(
            semantics["formulation"],
            "logit(market_probability) + learned_logit_correction",
        )
        self.assertLessEqual(semantics["max_reconstruction_error"], 1e-12)
        self.assertEqual(self.by_id[M10]["metrics"]["probability_quality"]["M10R"]["n"], 506)

    def test_m10_paired_deltas_are_same_row_and_lower_is_better(self):
        comparisons = self.by_id[M10]["metrics"]["paired_comparisons"]
        for name in ("MARKET", "M7R"):
            comparison = comparisons[name]
            self.assertTrue(comparison["same_row_paired"])
            self.assertTrue(comparison["lower_is_better"])
            self.assertEqual(comparison["n"], 506)
            self.assertLess(comparison["model_minus_comparator"]["brier"], 0)
            self.assertLess(comparison["model_minus_comparator"]["logloss"], 0)

    def test_remaining_backlog_is_exactly_nine(self):
        frozen = json.loads((repo_root() / TRANCHE_E_PATH).read_text(encoding="utf-8"))
        expected = sorted(set(frozen["adapter_backlog"]) - TRANCHE_F_IDS)
        self.assertEqual(self.payload["adapter_backlog"], expected)
        self.assertEqual(len(expected), 9)

    def test_management_command_writes_without_db_or_network(self):
        forbidden = AssertionError("Tranche F command attempted external work")
        with TemporaryDirectory() as temporary:
            output_root = Path(temporary) / "pass_b2_typed_tranche_f"
            with (
                patch.object(tranche_f, "OUTPUT_ROOT", output_root),
                patch("django.db.backends.utils.CursorWrapper.execute", side_effect=forbidden),
                patch("django.db.backends.utils.CursorWrapper.executemany", side_effect=forbidden),
                patch.object(socket, "create_connection", side_effect=forbidden),
            ):
                call_command(
                    "audit_magicscore_model_performance_typed_tranche_f",
                    stdout=io.StringIO(),
                )
            self.assertEqual(
                {path.name for path in output_root.iterdir()},
                {"typed_adapter_backlog.json", "typed_performance.json", "typed_performance.txt"},
            )

    def test_shared_framework_is_used_by_both_adapters(self):
        m7 = adapt_m7(evidence_index=self.evidence_index)
        m10 = adapt_m10(evidence_index=self.evidence_index)
        self.assertEqual(m7["adapter"], "CANDIDATE_VALUE_HISTORICAL_TIME_HELD")
        self.assertEqual(m10["adapter"], "CANDIDATE_VALUE_HISTORICAL_TIME_HELD")

    def test_target_selection_and_manifest_are_declared_inputs(self):
        self.assertTrue((repo_root() / TARGET_SELECTION_PATH).is_file())
        self.assertTrue((repo_root() / EVIDENCE_MANIFEST_PATH).is_file())
