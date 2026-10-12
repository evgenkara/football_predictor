"""BV-002B-EXP1R1 corrected-contract tests use no provider or production data."""
from unittest.mock import patch

import numpy as np
from django.test import SimpleTestCase

from football.research.exp1 import (
    CLASS_ORDER, CONSENSUS_VERSION, closing_probabilities, digest, feature_schema,
    metrics, model_definitions,
)
from football.research.exp1r1 import (
    FEATURE_SCHEMA_SHA256, GB_V1_HISTORICAL_METRICS, SEALED_TEST_IDS_SHA256,
    _fit_gb_v2, experiment_config, gb_v2_definition, gb_v2_specification,
    logistic_signature, prediction_hash,
)
from football.research.exp2 import audit_gb_v1_definition


class Exp1R1ContractTests(SimpleTestCase):
    def setUp(self):
        requests_blocker = patch("requests.sessions.Session.request",
                                 side_effect=AssertionError("External HTTP forbidden"))
        urllib_blocker = patch("urllib.request.OpenerDirector.open",
                               side_effect=AssertionError("External HTTP forbidden"))
        requests_blocker.start(); urllib_blocker.start()
        self.addCleanup(requests_blocker.stop); self.addCleanup(urllib_blocker.stop)
        rng = np.random.default_rng(20260913)
        self.x_train = rng.normal(size=(60, 50))
        self.y_train = np.asarray([0, 1, 2] * 20)
        self.x_validation = rng.normal(size=(9, 50))

    def test_gb_v1_is_retained_as_contract_invalid(self):
        self.assertFalse(audit_gb_v1_definition()["contract_matches_implementation"])
        self.assertEqual(GB_V1_HISTORICAL_METRICS["status"], "CONTRACT_INVALIDATED")

    def test_gb_v2_disables_early_stopping(self):
        estimator = gb_v2_definition().named_steps["classifier"]
        self.assertIs(estimator.early_stopping, False)

    def test_gb_v2_removes_internal_validation_fraction(self):
        estimator = gb_v2_definition().named_steps["classifier"]
        self.assertIsNone(estimator.validation_fraction)

    def test_gb_v2_preserves_fixed_iteration_count(self):
        estimator = gb_v2_definition().named_steps["classifier"]
        self.assertEqual(estimator.max_iter, 100)

    def test_gb_v2_executes_all_iterations_without_validation_scores(self):
        model, probabilities = _fit_gb_v2(self.x_train, self.y_train, self.x_validation)
        estimator = model.named_steps["classifier"]
        self.assertFalse(estimator.do_early_stopping_)
        self.assertEqual(estimator.n_iter_, 100)
        self.assertEqual(len(estimator.validation_score_), 0)
        self.assertEqual(probabilities.shape, (9, 3))

    def test_train_only_preprocessor_fit_count(self):
        model, _ = _fit_gb_v2(self.x_train, self.y_train, self.x_validation)
        self.assertEqual(model.named_steps["imputer"].fit_sample_count_, len(self.x_train))

    def test_validation_is_not_a_fit_scope(self):
        config = experiment_config("matrix.gz")
        self.assertFalse(config["validation_fitting"])
        self.assertEqual(config["allowed_splits"], ["TRAIN", "VALIDATION"])

    def test_historical_test_remains_sealed(self):
        config = experiment_config("matrix.gz")
        self.assertFalse(config["historical_test_access"])
        self.assertEqual(SEALED_TEST_IDS_SHA256,
                         "245282aac61e2331a04b51b59b304a3b7b841664a23fa72b5c5dffeaa9f8e9eb")

    def test_prospective_b2_is_inaccessible(self):
        self.assertFalse(experiment_config("matrix.gz")["prospective_b2_access"])

    def test_feature_schema_is_unchanged(self):
        self.assertEqual(len(feature_schema()), 50)
        self.assertEqual(digest(feature_schema()), FEATURE_SCHEMA_SHA256)

    def test_logistic_configuration_is_unchanged(self):
        expected = model_definitions()["FOOTBALL_LOGISTIC_V1"]
        signature = logistic_signature()
        self.assertEqual(signature["classifier"],
                         expected.named_steps["classifier"].get_params(deep=False))
        self.assertEqual(signature["imputer"]["strategy"], "median")
        self.assertTrue(signature["imputer"]["add_indicator"])
        self.assertEqual(signature["imputer"]["missing_values"], "NaN_SENTINEL")

    def test_market_baseline_definition_is_unchanged(self):
        row = {"market_consensus": {"version": CONSENSUS_VERSION,
                                    "probabilities": {"HOME": .5, "DRAW": .3, "AWAY": .2}}}
        self.assertEqual(closing_probabilities([row]).tolist(), [[.5, .3, .2]])

    def test_class_order_is_unchanged(self):
        self.assertEqual(CLASS_ORDER, ("HOME", "DRAW", "AWAY"))
        self.assertEqual(gb_v2_specification()["class_order"], list(CLASS_ORDER))

    def test_probability_rows_sum_to_one(self):
        _, probabilities = _fit_gb_v2(self.x_train, self.y_train, self.x_validation)
        self.assertTrue(np.allclose(probabilities.sum(axis=1), 1.0, rtol=0, atol=1e-12))

    def test_metrics_and_prediction_hash_are_deterministic(self):
        _, one = _fit_gb_v2(self.x_train, self.y_train, self.x_validation)
        _, two = _fit_gb_v2(self.x_train, self.y_train, self.x_validation)
        y = np.asarray([0, 1, 2] * 3)
        self.assertTrue(np.array_equal(one, two))
        self.assertEqual(prediction_hash(one), prediction_hash(two))
        self.assertEqual(metrics(y, one), metrics(y, two))

    def test_model_config_hash_is_new_and_deterministic(self):
        one, two = gb_v2_specification(), gb_v2_specification()
        self.assertEqual(one["model_config_sha256"], two["model_config_sha256"])
        self.assertNotEqual(one["estimator_parameters_sha256"],
                            audit_gb_v1_definition()["estimator_parameters_sha256"])

    def test_no_external_http(self):
        import requests
        import urllib.request
        with self.assertRaises(AssertionError):
            requests.get("https://example.invalid")
        with self.assertRaises(AssertionError):
            urllib.request.urlopen("https://example.invalid")
