"""BV-002B-EXP1 protocol tests use synthetic files and prohibit HTTP."""
from copy import deepcopy
import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
from django.test import SimpleTestCase

from football.research.exp1 import (
    CLASS_ORDER, CONSENSUS_VERSION, EXPECTED_COUNTS, INPUT_SHA256, RANDOM_SEED,
    SealedDataError, calibration, closing_probabilities, digest, extract_features,
    feature_schema, load_development_rows, load_report, metrics, model_definitions,
    multiclass_brier, multiclass_log_loss, run, validate_row,
)


def window(matches=5, points=1.5, goals_for=1.2, goals_against=1.0, latest="2020-01-01T00:00:00+00:00"):
    return {
        "matches": matches, "points_avg": points, "goals_for_avg": goals_for,
        "goals_against_avg": goals_against, "latest_kickoff": latest,
        "match_ids": list(range(100, 100 + matches)),
    }


def row(mid, split, label="HOME", kickoff="2020-02-01T00:00:00+00:00"):
    side = {
        "last_3": window(3), "last_5": window(), "last_10": window(7),
        "season_to_date": window(9),
        "last_5_same_venue": {"HOME": window(2), "AWAY": window(3)},
    }
    return {
        "target_match_id": mid, "target_kickoff": kickoff, "chronological_split": split,
        "research_universe": ["UNIVERSE_A"], "historical_cohort_type": "HIST_MARKET_CLOSING",
        "source_market_timing_class": "CLOSING", "label": label,
        "target_statistics_exposed": False, "target_lineups_exposed": False,
        "target_injuries_exposed": False,
        "football_features": {"home": deepcopy(side), "away": deepcopy(side),
                              "feature_time_rule": "prior_match.kickoff < target.kickoff"},
        "market_consensus": {"version": CONSENSUS_VERSION, "bookmakers": 2,
                             "probabilities": {"HOME": .5, "DRAW": .3, "AWAY": .2}},
    }


def write_matrix(path, rows, sealed=b'{"chronological_split":"HISTORICAL_TEST","label":INVALID}\n'):
    with gzip.open(path, "wb") as stream:
        for value in rows:
            stream.write((json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode())
        stream.write(sealed)


class Exp1ProtocolTests(SimpleTestCase):
    def setUp(self):
        blocker = patch("requests.sessions.Session.request", side_effect=AssertionError("External HTTP forbidden"))
        urllib_blocker = patch("urllib.request.OpenerDirector.open",
                               side_effect=AssertionError("External HTTP forbidden"))
        blocker.start(); urllib_blocker.start()
        self.addCleanup(blocker.stop); self.addCleanup(urllib_blocker.stop)

    def test_frozen_input_and_counts_are_declared(self):
        self.assertEqual(EXPECTED_COUNTS, {"TRAIN": 45861, "VALIDATION": 12118})
        self.assertEqual(len(INPUT_SHA256), 64)

    def test_loader_exposes_only_train_and_validation(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "matrix.gz"
            write_matrix(path, [row(1, "TRAIN"), row(2, "VALIDATION")])
            loaded = load_development_rows(path, expected_sha256=None,
                                           expected_counts={"TRAIN": 1, "VALIDATION": 1})
            self.assertEqual(set(loaded), {"TRAIN", "VALIDATION"})

    def test_historical_test_label_is_never_parsed(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "matrix.gz"
            write_matrix(path, [row(1, "TRAIN"), row(2, "VALIDATION")])
            loaded = load_development_rows(path, expected_sha256=None,
                                           expected_counts={"TRAIN": 1, "VALIDATION": 1})
            self.assertEqual(len(loaded["VALIDATION"]), 1)

    def test_missing_sealed_boundary_is_rejected(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "matrix.gz"
            with gzip.open(path, "wt") as stream:
                stream.write(json.dumps(row(1, "TRAIN")) + "\n")
            with self.assertRaises(SealedDataError):
                load_development_rows(path, expected_sha256=None, expected_counts=None)

    def test_prospective_cohort_is_rejected(self):
        prospective = row(3, "PROSPECTIVE_MAGICSCORE")
        with self.assertRaises(SealedDataError):
            validate_row(prospective)

    def test_feature_schema_is_deterministic(self):
        self.assertEqual(feature_schema(), feature_schema())
        self.assertEqual(digest(feature_schema()), digest(list(feature_schema())))

    def test_target_and_market_are_excluded_from_features(self):
        schema = " ".join(feature_schema()).lower()
        self.assertNotIn("label", schema)
        self.assertNotIn("target", schema)
        self.assertNotIn("market", schema)
        self.assertNotIn("odds", schema)

    def test_future_and_same_kickoff_history_are_rejected(self):
        value = row(1, "TRAIN")
        value["football_features"]["home"]["last_3"]["latest_kickoff"] = value["target_kickoff"]
        # Frozen HIST2 supplies the strict rule; EXP1 independently checks all consumed window times.
        with self.assertRaises(ValueError):
            validate_row(value)

    def test_imputer_and_scaler_fit_only_train_rows(self):
        x = np.asarray([[1.0] * 50, [np.nan] * 50, [2.0] * 50])
        y = np.asarray([0, 1, 2])
        model = model_definitions()["FOOTBALL_LOGISTIC_V1"].fit(x, y)
        self.assertEqual(model.named_steps["imputer"].fit_sample_count_, 3)
        self.assertEqual(model.named_steps["scaler"].fit_sample_count_, 3)

    def test_probability_rows_sum_to_one(self):
        result = metrics(np.asarray([0, 1]), np.asarray([[.5, .3, .2], [.1, .7, .2]]))
        self.assertEqual(result["n"], 2)
        with self.assertRaises(ValueError):
            metrics(np.asarray([0]), np.asarray([[.5, .3, .3]]))

    def test_class_order_is_fixed(self):
        self.assertEqual(CLASS_ORDER, ("HOME", "DRAW", "AWAY"))

    def test_brier_implementation(self):
        self.assertAlmostEqual(multiclass_brier([0], [[.5, .25, .25]]), .375)

    def test_log_loss_implementation_and_clipping(self):
        self.assertAlmostEqual(multiclass_log_loss([0], [[.5, .25, .25]]), -np.log(.5))
        self.assertTrue(np.isfinite(multiclass_log_loss([0], [[0, .5, .5]])))

    def test_closing_consensus_contract_is_unchanged(self):
        value = row(1, "VALIDATION")
        validate_row(value)
        self.assertEqual(closing_probabilities([value]).tolist(), [[.5, .3, .2]])
        value["market_consensus"]["version"] = "other"
        with self.assertRaises(ValueError):
            validate_row(value)

    def test_market_baseline_uses_closing_only(self):
        value = row(1, "VALIDATION")
        value["source_market_timing_class"] = "EARLY_COLLECTED"
        with self.assertRaises(ValueError):
            validate_row(value)

    def test_football_features_contain_no_market_probability(self):
        value = row(1, "TRAIN")
        a = extract_features(value)
        value["market_consensus"]["probabilities"] = {"HOME": .1, "DRAW": .1, "AWAY": .8}
        self.assertEqual(a, extract_features(value))

    def test_no_random_shuffle_and_seed_fixed(self):
        self.assertEqual(RANDOM_SEED, 20260913)
        gradient = model_definitions()["FOOTBALL_GB_V1"].named_steps["classifier"]
        self.assertEqual(gradient.random_state, RANDOM_SEED)

    def test_calibration_bins_are_fixed_and_reconcile(self):
        result = calibration([0, 1], [[.7, .2, .1], [.1, .8, .1]])
        self.assertEqual(result["bins"], 10)
        self.assertTrue(all(sum(item["count"] for item in value["bins"]) == 2
                            for value in result["class_wise"].values()))

    def test_prediction_hash_replay_and_manifest_reconciliation(self):
        train = [row(1, "TRAIN", "HOME"), row(2, "TRAIN", "DRAW"), row(3, "TRAIN", "AWAY")]
        validation = [row(4, "VALIDATION", "HOME", "2022-01-01T00:00:00+00:00")]
        # Ensure non-constant rows so model fitting is representative.
        for index, value in enumerate(train + validation):
            value["football_features"]["home"]["last_3"]["points_avg"] += index * .1
        with TemporaryDirectory() as directory:
            root = Path(directory); matrix = root / "matrix.gz"
            write_matrix(matrix, train + validation)
            first = root / "first"; second = root / "second"
            a = run(matrix, first, expected_sha256=None, expected_counts={"TRAIN": 3, "VALIDATION": 1})
            b = run(matrix, second, expected_sha256=None, expected_counts={"TRAIN": 3, "VALIDATION": 1})
            self.assertEqual(a["hashes"]["prediction_arrays_sha256"],
                             b["hashes"]["prediction_arrays_sha256"])
            self.assertEqual(load_report(first)["counts"], {"TRAIN": 3, "VALIDATION": 1})

    def test_no_external_http(self):
        import requests
        import urllib.request
        with self.assertRaises(AssertionError):
            requests.get("https://example.invalid")
        with self.assertRaises(AssertionError):
            urllib.request.urlopen("https://example.invalid")
