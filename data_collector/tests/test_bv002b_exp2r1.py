"""BV-002B-EXP2R1 deterministic diagnostics and sealing tests."""
import inspect
import json
from pathlib import Path
from unittest.mock import patch

import numpy as np
from django.core.management.base import CommandError
from django.test import SimpleTestCase

from football.management.commands.run_bv002b_exp2r1 import Command as Exp2R1Command
from football.management.commands.run_bv002b_exp3 import Command as Exp3Command
from football.research.exp1 import CLASS_ORDER, digest, feature_schema, metrics
from football.research.exp1r1 import GB_V1_HISTORICAL_METRICS
from football.research.exp2r1 import (
    CONFIDENCE_BINS, DIAGNOSTIC_MODELS, EXP2_SEALED_MANIFEST_SHA256,
    FEATURE_SCHEMA_SHA256, FUTURE_TEST_MODELS, GB_V2_CONFIG_SHA256,
    GB_V2_PARAMETERS_SHA256, MISSINGNESS_MATERIAL_DELTA, SEALED_TEST_IDS_SHA256,
    _selection_decision, calibration_diagnostics, candidate_specification,
    class_diagnostics, confidence_diagnostics, diagnostic_config, draw_diagnostics,
    future_test_protocol, league_diagnostics, paired_bootstrap, permutation_importance,
    temporal_diagnostics, verify_frozen_candidate, verify_sealed_manifest,
)


class Exp2R1Tests(SimpleTestCase):
    def setUp(self):
        requests_blocker = patch("requests.sessions.Session.request",
                                 side_effect=AssertionError("External HTTP forbidden"))
        urllib_blocker = patch("urllib.request.OpenerDirector.open",
                               side_effect=AssertionError("External HTTP forbidden"))
        requests_blocker.start(); urllib_blocker.start()
        self.addCleanup(requests_blocker.stop); self.addCleanup(urllib_blocker.stop)
        self.y = np.asarray([0, 1, 2, 0, 1, 2])
        self.gb = np.asarray([
            [.50, .28, .22], [.40, .32, .28], [.32, .28, .40],
            [.45, .30, .25], [.36, .34, .30], [.28, .29, .43],
        ])
        self.logistic = np.asarray([
            [.48, .29, .23], [.41, .30, .29], [.33, .28, .39],
            [.44, .30, .26], [.37, .32, .31], [.29, .29, .42],
        ])
        self.market = np.asarray([
            [.52, .27, .21], [.38, .35, .27], [.31, .28, .41],
            [.47, .29, .24], [.35, .36, .29], [.27, .28, .45],
        ])
        self.predictions = {
            "HISTORICAL_CLOSING_MARKET_BASELINE": self.market,
            "FOOTBALL_LOGISTIC_V1": self.logistic,
            "FOOTBALL_GB_V2": self.gb,
        }

    def test_gb_v2_spec_unchanged_from_exp1r1(self):
        path = Path("research/output/exp1r1/gb_v2_estimator_spec.json")
        spec = verify_frozen_candidate(path)
        self.assertEqual(spec["estimator_parameters_sha256"], GB_V2_PARAMETERS_SHA256)
        self.assertEqual(spec["model_config_sha256"], GB_V2_CONFIG_SHA256)

    def test_gb_v1_cannot_become_candidate(self):
        config = diagnostic_config()
        self.assertEqual(GB_V1_HISTORICAL_METRICS["status"], "CONTRACT_INVALIDATED")
        self.assertEqual(config["permanently_ineligible"], ["FOOTBALL_GB_V1"])

    def test_historical_test_manifest_stays_sealed_and_label_free(self):
        path = Path("research/output/exp2/sealed_historical_test_manifest.json")
        manifest = verify_sealed_manifest(path)
        self.assertTrue(manifest["sealed"])
        self.assertEqual(manifest["ids_sha256"], SEALED_TEST_IDS_SHA256)
        self.assertEqual(EXP2_SEALED_MANIFEST_SHA256,
                         "7ff79a4cf79dc664e90295ccad825802f5fecc4c5bbc9e0e84355ab02055d593")
        serialized = json.dumps(manifest).lower()
        for token in ("label", "outcome", "prediction", "metric"):
            self.assertNotIn(token, serialized)

    def test_zero_test_labels_are_configured(self):
        self.assertFalse(diagnostic_config()["historical_test_evaluation_available"])
        self.assertTrue(future_test_protocol()["sealed_during_exp2r1"])

    def test_b2_is_inaccessible(self):
        self.assertFalse(diagnostic_config()["prospective_b2_access"])

    def test_bootstrap_is_paired_and_observed_delta_reconciles(self):
        value = paired_bootstrap(self.y, self.gb, self.logistic, resamples=50)
        self.assertTrue(value["paired_same_match_indices"])
        expected = (metrics(self.y, self.gb)["log_loss"]
                    - metrics(self.y, self.logistic)["log_loss"])
        self.assertAlmostEqual(value["log_loss"]["observed_delta"], expected)

    def test_bootstrap_is_deterministic(self):
        one = paired_bootstrap(self.y, self.gb, self.logistic, resamples=50)
        two = paired_bootstrap(self.y, self.gb, self.logistic, resamples=50)
        self.assertEqual(one, two)

    def test_temporal_slices_reconcile(self):
        rows = [
            {"target_kickoff": f"2021-08-0{i + 1}", "division": "E0"} for i in range(3)
        ] + [{"target_kickoff": f"2022-08-0{i + 1}", "division": "E0"} for i in range(3)]
        value = temporal_diagnostics(rows, self.y, self.predictions)
        self.assertEqual(sum(item["n"] for item in value), len(self.y))

    def test_league_slices_reconcile_supported_rows(self):
        rows = [{"division": "E0"} for _ in range(100)] + [{"division": "TINY"} for _ in range(2)]
        y = np.resize(self.y, 102)
        predictions = {name: np.resize(value, (102, 3)) for name, value in self.predictions.items()}
        # np.resize repeats whole arrays and preserves each probability row here.
        result = league_diagnostics(rows, y, predictions)
        self.assertEqual(result["summary"]["supported_rows"], 100)
        self.assertEqual(result["summary"]["supported_leagues"], 1)

    def test_class_diagnostics_reconcile(self):
        value = class_diagnostics(self.y, self.predictions)
        for model in DIAGNOSTIC_MODELS:
            self.assertEqual(sum(item["n"] for item in value[model].values()), len(self.y))

    def test_draw_diagnostics_reconcile_ranks(self):
        value = draw_diagnostics(self.y, self.predictions)["FOOTBALL_GB_V2"]
        self.assertLessEqual(value["highest_probability_rate"] + value["second_highest_probability_rate"], 1)
        self.assertLessEqual(value["mean_draw_minus_argmax_probability"], 0)

    def test_confidence_bins_reconcile(self):
        value = confidence_diagnostics(self.y, self.predictions)
        self.assertEqual(len(CONFIDENCE_BINS), 6)
        for bins in value.values():
            self.assertEqual(sum(item["n"] for item in bins), len(self.y))

    def test_calibration_bins_reconcile(self):
        value = calibration_diagnostics(self.y, self.predictions)
        for model in DIAGNOSTIC_MODELS:
            for item in value[model]["class_wise"].values():
                self.assertEqual(sum(bin_value["count"] for bin_value in item["bins"]), len(self.y))

    def test_no_validation_fitting_occurs(self):
        self.assertFalse(diagnostic_config()["validation_fitting"])

    def test_no_new_model_search(self):
        config = diagnostic_config()
        self.assertFalse(config["model_search"])
        self.assertEqual(config["candidate_models"], ["FOOTBALL_GB_V2", "FOOTBALL_LOGISTIC_V1"])

    def test_candidate_spec_is_deterministic_and_source_unchanged(self):
        source = verify_frozen_candidate("research/output/exp1r1/gb_v2_estimator_spec.json")
        before = json.loads(json.dumps(source))
        one, two = candidate_specification(source), candidate_specification(source)
        self.assertEqual(one, two)
        self.assertEqual(source, before)

    def test_test_models_list_is_frozen(self):
        self.assertEqual(tuple(future_test_protocol()["models"]), FUTURE_TEST_MODELS)

    def test_test_metrics_list_is_frozen(self):
        protocol = future_test_protocol()
        self.assertEqual(protocol["primary_metrics"],
                         ["multiclass_log_loss", "mean_summed_class_brier"])
        self.assertIn("macro_ece", protocol["secondary_metrics"])

    def test_test_success_thresholds_are_frozen(self):
        criteria = future_test_protocol()["success_criteria"]
        self.assertEqual(criteria["maximum_gb_v2_minus_logistic_log_loss"], .010)
        self.assertEqual(criteria["maximum_gb_v2_minus_logistic_brier"], .010)
        self.assertEqual(criteria["maximum_gb_v2_macro_ece"], .05)

    def test_selection_excludes_gb_when_a_gate_fails(self):
        overall = {name: metrics(self.y, values) for name, values in self.predictions.items()}
        bootstrap = paired_bootstrap(self.y, self.gb, self.logistic, resamples=50)
        temporal = [{"gb_v2_minus_logistic": {"log_loss": 0.02, "brier": 0.0}}]
        league = {"summary": {"worst_supported_gb_v2_vs_logistic": {"delta": 0.0}}}
        decision = _selection_decision(overall, bootstrap, temporal, league)
        self.assertEqual(decision["selected_football_candidate"], "FOOTBALL_LOGISTIC_V1")

    def test_exp2r1_has_no_authorization_option(self):
        parser = Exp2R1Command().create_parser("manage.py", "run_bv002b_exp2r1")
        self.assertNotIn("authorize_historical_test", {action.dest for action in parser._actions})

    def test_exp3_unauthorized_invocation_refuses(self):
        with self.assertRaises(CommandError):
            Exp3Command().handle(authorize_historical_test=False)

    def test_feature_importance_accepts_train_rows_only(self):
        signature = inspect.signature(permutation_importance)
        self.assertEqual(list(signature.parameters), ["train_rows"])
        source = inspect.getsource(permutation_importance)
        self.assertNotIn("load_development_rows", source)
        self.assertIn('"validation_rows_used": 0', source)
        self.assertIn('"historical_test_rows_used": 0', source)

    def test_schema_and_missingness_policy_are_frozen(self):
        self.assertEqual(len(feature_schema()), 50)
        self.assertEqual(digest(feature_schema()), FEATURE_SCHEMA_SHA256)
        self.assertEqual(MISSINGNESS_MATERIAL_DELTA, .05)

    def test_no_external_http(self):
        import requests
        import urllib.request
        with self.assertRaises(AssertionError):
            requests.get("https://example.invalid")
        with self.assertRaises(AssertionError):
            urllib.request.urlopen("https://example.invalid")
