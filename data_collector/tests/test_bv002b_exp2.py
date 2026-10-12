"""BV-002B-EXP2 fail-closed defect and sealed-identity tests."""
import gzip
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import get_commands
from django.test import SimpleTestCase

from football.management.commands.run_bv002b_exp2 import Command
from football.research.exp1 import CLASS_ORDER, feature_schema
from football.research.exp2 import (
    EXPECTED_TEST_ROWS, FEATURE_SCHEMA_SHA256, SAFE_TEST_PATTERNS,
    assert_test_manifest_safe, audit_gb_v1_definition, digest, experiment_config,
    sealed_historical_test_manifest,
)


def sealed_line(mid=1, split="HISTORICAL_TEST"):
    # INVALID proves the outcome value is never parsed as JSON.
    return (f'{{"chronological_split":"{split}","division":"E0","label":INVALID,'
            f'"target_kickoff":"2024-01-01T12:00:00+00:00","target_match_id":{mid}}}\n').encode()


class Exp2FailClosedTests(SimpleTestCase):
    def setUp(self):
        requests_blocker = patch("requests.sessions.Session.request",
                                 side_effect=AssertionError("External HTTP forbidden"))
        urllib_blocker = patch("urllib.request.OpenerDirector.open",
                               side_effect=AssertionError("External HTTP forbidden"))
        requests_blocker.start(); urllib_blocker.start()
        self.addCleanup(requests_blocker.stop); self.addCleanup(urllib_blocker.stop)

    def test_gb_v1_contract_defect_is_detected(self):
        audit = audit_gb_v1_definition()
        self.assertFalse(audit["contract_matches_implementation"])
        self.assertTrue(audit["effective_behavior"]["early_stopping_enabled_for_train_size"])
        self.assertTrue(audit["effective_behavior"]["randomized_internal_validation_split"])

    def test_estimator_audit_hash_is_deterministic(self):
        one, two = audit_gb_v1_definition(), audit_gb_v1_definition()
        self.assertEqual(one["estimator_parameters_sha256"], two["estimator_parameters_sha256"])

    def test_exp1_schema_and_class_order_remain_frozen(self):
        self.assertEqual(digest(feature_schema()), FEATURE_SCHEMA_SHA256)
        self.assertEqual(CLASS_ORDER, ("HOME", "DRAW", "AWAY"))

    def test_sealed_manifest_does_not_parse_test_outcome(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "matrix.gz"
            with gzip.open(path, "wb") as stream:
                stream.write(sealed_line())
            manifest = sealed_historical_test_manifest(path, expected_rows=1)
            self.assertEqual(manifest["row_count"], 1)
            self.assertTrue(manifest["sealed"])

    def test_sealed_manifest_contains_only_safe_projection(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "matrix.gz"
            with gzip.open(path, "wb") as stream:
                stream.write(sealed_line())
            manifest = sealed_historical_test_manifest(path, expected_rows=1)
            self.assertEqual(manifest["safe_projection"], sorted(SAFE_TEST_PATTERNS))
            self.assertNotIn("label", str(manifest).lower())
            self.assertNotIn("outcome", str(manifest).lower())
            self.assertNotIn("prediction", str(manifest).lower())
            self.assertNotIn("metric", str(manifest).lower())

    def test_manifest_safety_guard_rejects_forbidden_fields(self):
        for field in ("labels", "outcome_distribution", "model_metrics", "predictions"):
            with self.assertRaises(ValueError):
                assert_test_manifest_safe({field: []})

    def test_sealed_manifest_hash_replays(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "matrix.gz"
            with gzip.open(path, "wb") as stream:
                stream.write(sealed_line(1)); stream.write(sealed_line(2))
            one = sealed_historical_test_manifest(path, expected_rows=2)
            two = sealed_historical_test_manifest(path, expected_rows=2)
            self.assertEqual(one, two)

    def test_sealed_manifest_count_must_match(self):
        self.assertEqual(EXPECTED_TEST_ROWS, 16896)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "matrix.gz"
            with gzip.open(path, "wb") as stream:
                stream.write(sealed_line())
            with self.assertRaises(ValueError):
                sealed_historical_test_manifest(path, expected_rows=2)

    def test_prospective_rows_are_inaccessible(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "matrix.gz"
            with gzip.open(path, "wb") as stream:
                stream.write(sealed_line(1, "PROSPECTIVE_MAGICSCORE"))
            with self.assertRaises(ValueError):
                sealed_historical_test_manifest(path, expected_rows=0)

    def test_no_validation_diagnostics_or_fitting_after_defect(self):
        config = experiment_config()
        self.assertFalse(config["validation_diagnostics_executed"])
        self.assertFalse(config["validation_fitting"])
        self.assertFalse(config["calibration_fitting"])

    def test_no_model_search_introduced(self):
        self.assertFalse(experiment_config()["model_search"])

    def test_exp2_command_has_no_test_authorization_option(self):
        parser = Command().create_parser("manage.py", "run_bv002b_exp2")
        destinations = {action.dest for action in parser._actions}
        self.assertNotIn("authorize_historical_test", destinations)
        self.assertIsNone(experiment_config()["historical_test_authorization_option"])

    def test_future_test_command_is_not_implemented(self):
        self.assertNotIn("run_bv002b_historical_test_once", get_commands())
        self.assertFalse(experiment_config()["future_historical_test_command_implemented"])

    def test_no_external_http(self):
        import requests
        import urllib.request
        with self.assertRaises(AssertionError):
            requests.get("https://example.invalid")
        with self.assertRaises(AssertionError):
            urllib.request.urlopen("https://example.invalid")
