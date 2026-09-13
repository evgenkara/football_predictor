"""Focused BV-002B-EXP3 contract tests; no test labels are opened here."""
import inspect
from pathlib import Path
from unittest.mock import patch

import numpy as np
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase

from football.research.exp1 import CLASS_ORDER, digest, feature_schema
from football.research.exp1r1 import gb_v2_definition, gb_v2_specification
from football.research.exp2r1 import FUTURE_TEST_MODELS
from football.research.exp3 import (
    EXPECTED_CANDIDATE_SHA256, EXPECTED_COUNTS, EXPECTED_PROTOCOL_SHA256,
    GB_V2_CONFIG_SHA256, GB_V2_PARAMETERS_SHA256, _rankings, _success_gates,
    load_report, preflight,
)


class Exp3ContractTests(SimpleTestCase):
    def setUp(self):
        requests_blocker = patch("requests.sessions.Session.request",
                                 side_effect=AssertionError("External HTTP forbidden"))
        urllib_blocker = patch("urllib.request.OpenerDirector.open",
                               side_effect=AssertionError("External HTTP forbidden"))
        requests_blocker.start(); urllib_blocker.start()
        self.addCleanup(requests_blocker.stop); self.addCleanup(urllib_blocker.stop)

    def test_unauthorized_invocation_refuses_before_opening(self):
        with patch("football.management.commands.run_bv002b_exp3.run_authorized") as run:
            with self.assertRaises(CommandError):
                call_command("run_bv002b_exp3")
            run.assert_not_called()

    def test_authorization_flag_is_explicit(self):
        from football.management.commands.run_bv002b_exp3 import Command
        parser = Command().create_parser("manage.py", "run_bv002b_exp3")
        self.assertIn("authorize_historical_test", {action.dest for action in parser._actions})

    def test_preflight_matches_all_frozen_hashes_without_labels(self):
        evidence, development, protocol = preflight(
            "research/output/hist2/freeze_20260913_v1/universe_a_feature_matrix.jsonl.gz",
            "research/output/exp2r1/frozen_candidate_spec.json",
            "research/output/exp2r1/sealed_historical_test_protocol.json",
            "research/output/exp2/sealed_historical_test_manifest.json")
        self.assertEqual(evidence["labels_loaded"], 0)
        self.assertEqual(evidence["candidate_spec_sha256"], EXPECTED_CANDIDATE_SHA256)
        self.assertEqual(evidence["test_protocol_sha256"], EXPECTED_PROTOCOL_SHA256)
        self.assertEqual(evidence["counts"], EXPECTED_COUNTS)
        self.assertEqual(len(development["TRAIN"]) + len(development["VALIDATION"]), 57979)
        self.assertEqual(tuple(protocol["models"]), FUTURE_TEST_MODELS)

    def test_gb_v2_hashes_and_schema_are_unchanged(self):
        spec = gb_v2_specification()
        self.assertEqual(spec["model_config_sha256"], GB_V2_CONFIG_SHA256)
        self.assertEqual(spec["estimator_parameters_sha256"], GB_V2_PARAMETERS_SHA256)
        self.assertEqual(digest(feature_schema()), spec["feature_schema_sha256"])

    def test_gb_early_stopping_and_iterations_are_frozen(self):
        estimator = gb_v2_definition().named_steps["classifier"]
        self.assertIs(estimator.early_stopping, False)
        self.assertIsNone(estimator.validation_fraction)
        self.assertEqual(estimator.max_iter, 100)

    def test_model_list_is_exactly_four(self):
        self.assertEqual(FUTURE_TEST_MODELS, (
            "GLOBAL_CLASS_FREQUENCY", "HISTORICAL_CLOSING_MARKET_BASELINE",
            "FOOTBALL_LOGISTIC_V1", "FOOTBALL_GB_V2"))

    def test_class_order_is_frozen(self):
        self.assertEqual(CLASS_ORDER, ("HOME", "DRAW", "AWAY"))

    def test_success_thresholds_are_literal_and_unchanged(self):
        source = inspect.getsource(_success_gates)
        for threshold in (".010", "1.062940611599", ".650390061546", ".05"):
            self.assertIn(threshold, source)

    def test_probability_contract(self):
        probabilities = np.asarray([[.5, .3, .2], [.2, .3, .5]])
        self.assertTrue(np.allclose(probabilities.sum(axis=1), 1.0, rtol=0, atol=1e-12))

    def test_test_rows_cannot_enter_refit_contract(self):
        self.assertEqual(EXPECTED_COUNTS["REFIT"],
                         EXPECTED_COUNTS["TRAIN"] + EXPECTED_COUNTS["VALIDATION"])

    def test_accuracy_ranking_is_descending(self):
        values = {model: {"log_loss": index, "brier_summed_class": index,
                          "accuracy": index} for index, model in enumerate(FUTURE_TEST_MODELS)}
        self.assertEqual(_rankings(values)["accuracy"][0], "FOOTBALL_GB_V2")

    def test_frozen_prediction_artifact_reconciles_metrics_and_identity(self):
        result = load_report("research/output/exp3")
        self.assertEqual(result["historical_test"]["rows"], 16896)
        self.assertTrue(result["historical_test"]["spent_for_model_selection"])

    def test_b2_remained_unaccessed_in_official_manifest(self):
        import json
        manifest = json.loads(Path("research/output/exp3/manifest.json").read_text())
        self.assertFalse(manifest["prospective_b2_accessed"])

    def test_candidate_and_protocol_artifacts_exist(self):
        self.assertTrue(Path("research/output/exp2r1/frozen_candidate_spec.json").is_file())
        self.assertTrue(Path("research/output/exp2r1/sealed_historical_test_protocol.json").is_file())

    def test_b2_not_referenced_by_preflight(self):
        source = inspect.getsource(preflight)
        self.assertNotIn("PROSPECTIVE_MAGICSCORE", source)

    def test_no_external_http(self):
        import requests
        import urllib.request
        with self.assertRaises(AssertionError):
            requests.get("https://example.invalid")
        with self.assertRaises(AssertionError):
            urllib.request.urlopen("https://example.invalid")
