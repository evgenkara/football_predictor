"""Synthetic CSV only: DB forbidden by SimpleTestCase; network and persistence blocked."""
import csv
import hashlib
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase
import numpy as np
import pandas as pd
from sklearn.impute import SimpleImputer
from sklearn.preprocessing import StandardScaler
from sklearn.linear_model import LogisticRegression

from predictions.services import core_vs_stats as service
from predictions.services import global_1x2_baseline as baseline
from predictions.services.feature_registry import COLUMN_REGISTRY, get_feature_profile
from predictions.services.global_dataset import COLUMNS
from predictions.management.commands.compare_global_feature_profiles_1x2 import Command


class CoreVsStatsTests(SimpleTestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dataset = Path(self.temp.name) / "input.csv"
        self.output = Path(self.temp.name) / "report.json"
        self.features = get_feature_profile("core_stats_v1")
        self.stats = [n for n in self.features if COLUMN_REGISTRY[n].layer == "statistics"]
        self.measurements = [n for n in self.stats if COLUMN_REGISTRY[n].group == "statistics"]
        self.counts = [n for n in self.stats if COLUMN_REGISTRY[n].group == "coverage"]
        self.rows = []
        for i in range(24):
            row = dict.fromkeys(COLUMNS, "")
            row.update({n: (i % 12 + j % 4) for j, n in enumerate(self.features)})
            row.update(match_id=i+1, target_result=("H", "D", "A")[i % 3],
                       start_timestamp="2023-12-31T23:59:59Z" if i < 12 else "2024-01-01T00:00:00Z")
            for n in self.measurements:
                row[n] = "" if i in (0, 12) else (0.12345678901234567 + i/7 if i < 12 else 1000+i/7)
            for n in self.counts:
                row[n] = 0 if i in (0, 12) else 1
            self.rows.append(row)
        self.write()
        for target in ("socket.socket.connect", "socket.getaddrinfo", "joblib.dump", "pickle.dump"):
            blocker = patch(target, side_effect=AssertionError(f"Forbidden: {target}"))
            blocker.start()
            self.addCleanup(blocker.stop)

    def write(self):
        with self.dataset.open("w", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=COLUMNS)
            writer.writeheader()
            writer.writerows(self.rows)

    def test_registry_contract_and_guards(self):
        with patch.object(service, "get_feature_profile", wraps=get_feature_profile) as registry:
            profiles = service.profiles()
        self.assertEqual([c.args[0] for c in registry.call_args_list], ["core_v1", "core_stats_v1"])
        self.assertEqual([len(p) for p in profiles.values()], [130, 514])
        self.assertEqual(len(self.stats), 384)
        self.assertEqual(len(self.counts), 192)
        self.assertTrue(all(COLUMN_REGISTRY[n].role == "feature" and COLUMN_REGISTRY[n].layer != "xg"
                            for n in self.features))
        for bad in ("target_result", "match_id", "home_overall_last_5_xg_avg"):
            with patch.object(service, "get_feature_profile", return_value=(*self.features[:-1], bad)):
                with self.assertRaises(ValueError):
                    service.profiles()

    def test_shared_train_only_fit_same_rows_parameters_and_no_artifacts(self):
        observed = {"imputer": [], "scaler": [], "classifier": []}

        def spy(name, original):
            def fit(estimator, X, y=None, **kwargs):
                observed[name].append((np.asarray(X, dtype=float).copy(), np.array(y), estimator))
                return original(estimator, X, y, **kwargs)
            return fit

        with patch.object(SimpleImputer, "fit", spy("imputer", SimpleImputer.fit)), \
             patch.object(StandardScaler, "fit", spy("scaler", StandardScaler.fit)), \
             patch.object(LogisticRegression, "fit", spy("classifier", LogisticRegression.fit)), \
             patch.object(baseline, "fit_probabilities", wraps=baseline.fit_probabilities) as fitter, \
             patch.object(baseline, "history_masks", wraps=baseline.history_masks) as history:
            report = service.compare(self.dataset)
        self.assertEqual(fitter.call_count, 2)
        self.assertIs(fitter.call_args_list[0].args[0], fitter.call_args_list[1].args[0])
        self.assertIs(fitter.call_args_list[0].args[1], fitter.call_args_list[1].args[1])
        history.assert_called_once()
        for name in observed:
            self.assertEqual([x.shape for x, _, _ in observed[name]], [(12, 130), (12, 514)])
        for i in range(2):
            x, _, imputer = observed["imputer"][i]
            np.testing.assert_array_equal(imputer.statistics_, np.nanmedian(x, axis=0))
            imputed = np.where(np.isnan(x), imputer.statistics_, x)
            sx, _, scaler = observed["scaler"][i]
            np.testing.assert_array_equal(sx, imputed)
            np.testing.assert_allclose(scaler.mean_, imputed.mean(axis=0))
            np.testing.assert_allclose(scaler.var_, imputed.var(axis=0))
            cx, cy, classifier = observed["classifier"][i]
            np.testing.assert_allclose(cx, scaler.transform(imputed))
            np.testing.assert_array_equal(cy, [r["target_result"] for r in self.rows[:12]])
            for key, value in baseline.LOGISTIC_PARAMETERS.items():
                self.assertEqual(classifier.get_params()[key], value)
        self.assertEqual(report["train"]["rows"], 12)
        self.assertEqual(report["validation"]["rows"], 12)
        for name in ("train", "validation"):
            q = report["missingness"][name]
            self.assertEqual(q["rows_with_any_missing_stats_feature"], 1)
            self.assertEqual(q["rows_with_all_stats_features_unavailable"], 1)
            self.assertEqual(q["rows_with_all_stats_features_null"], 0)
            self.assertEqual(len(q["top_30_missingness"]), 30)
        self.assertEqual(report["history_segments"]["stats_history_unavailable"]["rows"], 1)
        self.assertEqual(report["models"]["core_stats_v1"]["feature_count"], 514)
        self.assertEqual(report["registry_validation"], dict(statistics_count=384, xg_count=0, metadata_count=0, target_count=0))
        self.assertEqual(list(self.dataset.parent.iterdir()), [self.dataset])
        self.assertEqual(json.loads(json.dumps(report, allow_nan=False)), report)

    def test_compact_loader_exact_ml003b_regression(self):
        self.rows[12]["start_timestamp"] = "2024-12-31T23:59:59.999999Z"
        self.rows[13]["start_timestamp"] = "2024-01-01T02:00:00+02:00"
        # CORE decimals stress exact parsing equivalence as well as stats decimals.
        for i, row in enumerate(self.rows):
            row["elo_diff"] = str(0.12345678901234567 + i/7)
        self.write()
        intervals = baseline.date_intervals(**service.BOUNDS)
        core = get_feature_profile("core_v1")
        legacy_train, legacy_valid, _ = baseline.load_splits(self.dataset, intervals, core)
        train, valid, _ = baseline.load_splits(self.dataset, intervals, self.features,
                                               profile="core_stats_v1", numeric_read=True)
        for old, new in ((legacy_train, train), (legacy_valid, valid)):
            pd.testing.assert_frame_equal(old, new[old.columns])
        _, old_p, _, _ = baseline.fit_probabilities(legacy_train, legacy_valid, core, "reference")
        _, new_p, _, _ = baseline.fit_probabilities(train, valid, core, "comparison")
        np.testing.assert_array_equal(old_p, new_p)
        self.assertEqual(baseline.confidence_table(valid.target_result, old_p),
                         baseline.confidence_table(valid.target_result, new_p))

    def test_compact_loader_across_chunk_boundaries(self):
        read_csv = pd.read_csv

        def small_chunks(*args, **kwargs):
            if "chunksize" in kwargs:
                kwargs["chunksize"] = 5
            return read_csv(*args, **kwargs)

        intervals = baseline.date_intervals(**service.BOUNDS)
        expected = baseline.load_splits(self.dataset, intervals, self.features, profile="core_stats_v1")
        with patch.object(baseline.pd, "read_csv", side_effect=small_chunks):
            actual = baseline.load_splits(self.dataset, intervals, self.features,
                                          profile="core_stats_v1", numeric_read=True)
        for old, new in zip(expected[:2], actual[:2]):
            pd.testing.assert_frame_equal(old, new)

    def test_all_null_train_stops_before_fit_and_reports_missingness(self):
        for row in self.rows[:12]:
            row[self.measurements[0]] = ""
        self.write()
        progress = io.StringIO()
        with patch.object(baseline, "fit_probabilities") as fit, self.assertRaisesMessage(ValueError, "All-null train features"):
            service.compare(self.dataset, progress=progress.write)
        fit.assert_not_called()
        self.assertIn(self.measurements[0], progress.getvalue())
        self.assertIn("all_null_stats_features", progress.getvalue())

    def test_validation_null_and_constants_retained(self):
        for row in self.rows[:12]:
            row[self.measurements[0]] = 7
        for row in self.rows[12:]:
            row[self.measurements[0]] = ""
        self.write()
        report = service.compare(self.dataset)
        self.assertIn(self.measurements[0], report["missingness"]["train"]["constant_stats_features"])
        self.assertIn(self.measurements[0], report["missingness"]["validation"]["all_null_stats_features"])
        self.assertEqual(report["models"]["core_stats_v1"]["feature_count"], 514)

    def test_2025_boundaries_rejected_before_reading_and_csv_before_feature_read(self):
        with patch.object(service, "preflight_dates") as preflight, patch.object(baseline, "load_splits") as loader:
            for bounds in ({"validation_to": "2025-01-01"}, {"validation_to": "2024-11-30"}, {"train_from": "2019-01-01"}):
                with self.assertRaises(ValueError):
                    service.compare(self.dataset, **bounds)
            preflight.assert_not_called()
            loader.assert_not_called()
        for stamp in ("2025-01-01T00:00:00Z", "2019-12-31T23:59:59Z", "2024-12-31T23:30:00-01:00"):
            self.rows[-1]["start_timestamp"] = stamp
            self.rows[-1][self.measurements[0]] = "NEVER READ"
            self.write()
            with patch.object(baseline, "load_splits") as loader, self.assertRaisesMessage(ValueError, "bounded 2020-2024 CSV"):
                service.compare(self.dataset)
            loader.assert_not_called()

    def fixture(self):
        frame = pd.DataFrame(dict(match_id=[101, 102, 103, 104], target_result=["H", "A", "D", "H"],
                                  home_prior_matches=[4, 5, 6, 5], away_prior_matches=[5]*4,
                                  **{n: [0, 1, 0, 1] for n in self.counts}))
        core = np.array([[.75, .15, .10], [.1, .1, .8], [.4, .35, .25], [.6, .2, .2]])
        stats = np.array([[.2, .6, .2], [.1, .1, .8], [.1, .9, 0], [.9, .05, .05]])
        return frame, dict(core_v1=core, core_stats_v1=stats)

    def test_known_metrics_fixed_selection_hashes_bands_classes_and_ece(self):
        frame, probabilities = self.fixture()
        report = service.diagnostics(frame, probabilities)
        policy = report["candidate_policy_075"]
        self.assertEqual(policy["threshold"], .75)
        self.assertEqual(policy["core_v1"]["n"], 2)
        self.assertEqual(policy["core_stats_v1"]["n"], 3)
        self.assertEqual(policy["comparison"], dict(selected_count_delta=1, coverage_delta=.25, accuracy_delta=0))
        same = report["same_selection"]
        for selection, ids, expected in (("core_v1_selected", [101, 102], (1., .5)),
                                          ("core_stats_v1_selected", [102, 103, 104], (2/3, 1.))):
            row = same[selection]
            self.assertEqual(row["selection_identity"]["match_ids_sha256"], hashlib.sha256("\n".join(map(str, ids)).encode()).hexdigest())
            for i, name in enumerate(probabilities):
                self.assertEqual(row["models"][name]["selection_identity"], row["selection_identity"])
                self.assertEqual(row["models"][name]["accuracy"], expected[i])
        bands = report["calibration"]["core_stats_v1"]["confidence_bands"]
        self.assertEqual([b["n"] for b in bands], [0, 1, 0, 2])
        self.assertAlmostEqual(report["calibration"]["core_stats_v1"]["ece"], .6/4 + .2/4 + .1/2)
        metrics = baseline.probability_metrics(frame.target_result.to_numpy(), probabilities["core_stats_v1"])
        self.assertEqual(metrics["accuracy"], .75)
        self.assertAlmostEqual(metrics["balanced_accuracy"], 5/6)
        self.assertAlmostEqual(metrics["log_loss"], -np.log([.2, .8, .9, .9]).mean())
        self.assertAlmostEqual(metrics["brier"], (1.04 + .06 + .02 + .015)/4)
        self.assertEqual(report["class_diagnostics"]["core_stats_v1"]["per_class_precision"], dict(H=1., D=.5, A=1.))
        self.assertEqual(report["class_diagnostics"]["core_stats_v1"]["candidate_predicted_class_distribution"], dict(H=1, D=1, A=1))
        self.assertEqual([r["threshold"] for r in report["confidence_thresholds"]],
                         [.40, .45, .50, .55, .60, .65, .70, .75, .80, .85, .90])
        self.assertEqual(report["history_segments"]["cold_limited_history"]["rows"], 1)
        self.assertEqual(report["history_segments"]["stats_history_unavailable"]["rows"], 2)
        self.assertAlmostEqual(service.wilson(80, 100)["lower"], .7111708344)
        self.assertAlmostEqual(service.wilson(80, 100)["upper"], .8666330667)

    def test_empty_selection_and_prediction_validation(self):
        frame, p = self.fixture()
        p = {name: np.tile([.34, .33, .33], (4, 1)) for name in p}
        report = service.diagnostics(frame, p)
        self.assertIsNone(report["candidate_policy_075"]["comparison"]["accuracy_delta"])
        self.assertEqual(report["candidate_policy_075"]["core_stats_v1"]["wilson_95"], dict(lower=None, upper=None))
        json.dumps(report, allow_nan=False)
        with self.assertRaises(ValueError):
            service.diagnostics(frame, {"core_v1": p["core_v1"][:2]})

    def test_command_json_console_no_tuning_options_no_overwrite(self):
        parser = Command().create_parser("manage.py", "compare_global_feature_profiles_1x2")
        options = {o for action in parser._actions for o in action.option_strings}
        self.assertTrue(options.isdisjoint({"--threshold", "--C", "--solver", "--profile", "--test-from"}))
        stdout = io.StringIO()
        call_command("compare_global_feature_profiles_1x2", dataset=str(self.dataset), output=str(self.output), stdout=stdout)
        report = json.loads(self.output.read_text())
        self.assertEqual(report["status"], "PROVISIONAL_RESEARCH_RESULT")
        self.assertFalse(report["final_test"]["evaluated"])
        self.assertEqual({p.name for p in self.output.parent.iterdir()}, {"input.csv", "report.json"})
        for text in ("MAGICSCORE CORE vs STATS", "SAME-SELECTION", "CALIBRATION", "RUNTIME", str(self.output)):
            self.assertIn(text, stdout.getvalue())
        with self.assertRaises(CommandError):
            call_command("compare_global_feature_profiles_1x2", dataset=str(self.dataset), output=str(self.output))
        with self.assertRaises(TypeError):
            call_command("compare_global_feature_profiles_1x2", dataset=str(self.dataset), threshold=.8)

    def test_invalid_stats_counts_numeric_and_duplicate_rejected(self):
        for field, value in ((self.counts[0], -1), (self.counts[0], .5), (self.counts[0], ""),
                             (self.measurements[0], "inf"), (self.measurements[0], "NaN"),
                             (self.measurements[0], "broken"), ("match_id", 2)):
            original = self.rows[0][field]
            self.rows[0][field] = value
            self.write()
            with patch.object(baseline, "fit_probabilities") as fit, self.assertRaises(ValueError):
                service.compare(self.dataset)
            fit.assert_not_called()
            self.rows[0][field] = original
