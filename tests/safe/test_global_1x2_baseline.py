"""ML-003B: synthetic CSV, SimpleTestCase forbids DB, sockets denied."""
import csv
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase
from sklearn.exceptions import ConvergenceWarning
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler

from predictions.services import global_1x2_baseline as service
from predictions.services.feature_registry import COLUMN_REGISTRY, get_feature_profile
from predictions.services.global_dataset import COLUMNS


class GlobalBaselineTests(SimpleTestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dataset = Path(self.temp.name) / "input.csv"
        self.output = Path(self.temp.name) / "report.json"
        self.core = get_feature_profile("core_v1")
        self.bounds = dict(train_from="2020-01-01", train_to="2023-12-31",
                           validation_from="2024-01-01", validation_to="2024-12-31")
        self.rows = []
        labels = ["H", "H", "H", "D", "D", "A", "H", "D", "A"]
        for i in range(18):
            row = {name: "" for name in COLUMNS}
            row.update({n: float((i % 9) + (j % 4)) for j, n in enumerate(self.core)})
            row.update(match_id=i + 1, start_timestamp=("2023-12-31T23:59:59Z" if i < 9
                                                       else "2024-01-01T00:00:00Z"),
                       target_result=labels[i] if i < 9 else ["A", "D", "H"][i % 3])
            self.rows.append(row)
        # Distinct validation values expose any leaked fit/transformation.
        feature = self.core[3]
        for i, row in enumerate(self.rows):
            row[feature] = "" if i in (0, 1, 9) else (i if i < 9 else 10000 + i)
        self.write()
        self.network = patch("socket.socket.connect", side_effect=AssertionError("Network forbidden"))
        self.network.start()
        self.addCleanup(self.network.stop)
        self.dns = patch("socket.getaddrinfo", side_effect=AssertionError("DNS forbidden"))
        self.dns.start()
        self.addCleanup(self.dns.stop)

    def write(self, header=COLUMNS):
        with self.dataset.open("w", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=header, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(self.rows)

    def evaluate(self, **bounds):
        return service.evaluate(self.dataset, **(self.bounds | bounds))

    def test_end_to_end_train_only_fit_registry_and_no_artifacts(self):
        observed = {"imputer": [], "scaler": [], "classifier": []}
        originals = [SimpleImputer.fit, StandardScaler.fit, LogisticRegression.fit]

        def spy(name, original):
            def fit(estimator, X, y=None, **kwargs):
                observed[name].append((np.asarray(X, dtype=float).copy(), None if y is None else np.array(y), estimator))
                return original(estimator, X, y, **kwargs)
            return fit

        with patch.object(SimpleImputer, "fit", spy("imputer", originals[0])), \
             patch.object(StandardScaler, "fit", spy("scaler", originals[1])), \
             patch.object(LogisticRegression, "fit", spy("classifier", originals[2])), \
             patch.object(service, "get_feature_profile", wraps=get_feature_profile) as registry, \
             patch.object(service.pd, "read_csv", wraps=service.pd.read_csv) as reader:
            report = self.evaluate()
        registry.assert_called_once_with("core_v1")
        self.assertEqual(set(reader.call_args.kwargs["usecols"]),
                         {"match_id", "start_timestamp", "target_result", *self.core})
        core, elo = service.feature_sets()
        self.assertEqual(core, self.core)
        self.assertEqual(elo, tuple(n for n in core if COLUMN_REGISTRY[n].group == "core_elo"))
        self.assertEqual(len(elo), 4)
        self.assertTrue(all(COLUMN_REGISTRY[n].role == "feature" for n in core))
        for name in observed:
            self.assertEqual(len(observed[name]), 2)
            self.assertEqual([x.shape for x, _, _ in observed[name]], [(9, 4), (9, 130)])
        for index in range(2):
            x, y, imputer = observed["imputer"][index]
            np.testing.assert_allclose(imputer.statistics_, np.nanmedian(x, axis=0))
            imputed = np.where(np.isnan(x), imputer.statistics_, x)
            scaled_x, _, scaler = observed["scaler"][index]
            np.testing.assert_allclose(scaled_x, imputed)
            np.testing.assert_allclose(scaler.mean_, imputed.mean(axis=0))
            np.testing.assert_allclose(scaler.var_, imputed.var(axis=0))
            classifier_x, classifier_y, _ = observed["classifier"][index]
            np.testing.assert_allclose(classifier_x, scaler.transform(imputed))
            np.testing.assert_array_equal(classifier_y, [r["target_result"] for r in self.rows[:9]])
        self.assertEqual(report["feature_count"], 130)
        self.assertEqual(report["models"]["majority"]["train_majority_class"], "H")
        self.assertAlmostEqual(report["models"]["majority"]["accuracy"], 1 / 3)
        self.assertEqual(report["models"]["frequency"]["train_probabilities"], {"H": 4/9, "D": 3/9, "A": 2/9})
        self.assertEqual(report["train"]["rows"], 9)
        self.assertEqual(report["validation"]["rows"], 9)
        self.assertFalse(report["final_test"]["evaluated"])
        self.assertEqual(report["segments"]["cold_limited_history"]["rows"], 5)
        self.assertEqual(report["segments"]["mature_history"]["rows"], 4)
        self.assertEqual(report["segments"]["all_rows"]["models"]["core_logistic"]["accuracy"],
                         report["models"]["core_logistic"]["accuracy"])
        self.assertEqual(list(Path(self.temp.name).iterdir()), [self.dataset])
        service.write_report(report, self.output)
        self.assertEqual(json.loads(self.output.read_text()), report)
        self.assertEqual({p.suffix for p in Path(self.temp.name).iterdir()}, {".csv", ".json"})
        with self.assertRaises(FileExistsError):
            service.write_report(report, self.output)
        for model in ("elo_logistic", "core_logistic"):
            self.assertLess(report["models"][model]["max_probability_sum_error"], 1e-8)

    def test_future_outside_rows_never_evaluated(self):
        original = self.evaluate()
        self.rows.append(self.rows[0] | {"start_timestamp": "2025-01-01T00:00:00Z",
                                       "target_result": "DO NOT EVALUATE", self.core[0]: "bad"})
        self.write()
        report = self.evaluate()
        self.assertEqual(report["ignored_rows"], 1)
        self.assertEqual(report["confidence_thresholds"], original["confidence_thresholds"])
        for model in report["models"]:
            self.assertEqual(report["models"][model]["accuracy"], original["models"][model]["accuracy"])

    def test_boundary_rules(self):
        for bounds, error in (
            ({"validation_from": "2023-12-31"}, "overlap"),
            ({"train_from": "2024-01-01"}, "start"),
            ({"validation_to": "2025-01-01"}, "Final test is locked"),
            ({"validation_to": "2026-12-31"}, "Final test is locked"),
            ({"train_from": "2020-01-01T00:00:00Z"}, "UTC dates"),
            ({"train_to": "2022-12-31"}, "train is empty"),
            ({"validation_from": "2024-02-01"}, "validation is empty"),
        ):
            with self.subTest(bounds=bounds), self.assertRaisesMessage(ValueError, error):
                self.evaluate(**bounds)

    def test_calendar_end_inclusive_and_same_kickoff_isolation(self):
        self.rows[9]["start_timestamp"] = "2024-12-31T23:59:59.999999Z"
        self.rows[10]["start_timestamp"] = "2024-01-01T02:00:00+02:00"
        self.write()
        train, valid, _ = service.load_splits(self.dataset, service.date_intervals(**self.bounds), self.core)
        self.assertEqual(len(valid), 9)
        self.assertLess(train.start_timestamp.max(), valid.start_timestamp.min())
        self.assertFalse(set(train.start_timestamp) & set(valid.start_timestamp))

    def test_bad_targets_missing_classes_duplicates_and_invalid_timestamps(self):
        cases = [(0, "target_result", "X", "only H/D/A"),
                 (0, "target_result", "", "only H/D/A"),
                 (9, "match_id", 1, "Duplicate match_id"),
                 (1, "match_id", "01", "Duplicate match_id"),
                 (0, "match_id", "", "positive integer"),
                 (0, "start_timestamp", "nonsense", "timezone-aware"),
                 (0, "start_timestamp", "2023-12-31T23:59:59", "timezone-aware"),
                 (0, "start_timestamp", "2023-99-99T00:00:00Z", "Invalid kickoff timestamp")]
        for index, field, value, error in cases:
            original = self.rows[index][field]
            self.rows[index][field] = value
            self.write()
            with self.subTest(field=field, value=value), self.assertRaisesMessage(ValueError, error):
                self.evaluate()
            self.rows[index][field] = original
        for indices in (range(9), range(9, 18)):
            saved = [r.copy() for r in self.rows]
            for i in indices:
                if self.rows[i]["target_result"] == "A":
                    self.rows[i]["target_result"] = "H"
            self.write()
            with self.assertRaisesMessage(ValueError, "missing class"):
                self.evaluate()
            self.rows = saved

    def test_exact_duplicate_and_nonconvergence_stop(self):
        self.rows.append(self.rows[0].copy())
        self.write()
        with self.assertRaisesMessage(ValueError, "Duplicate match_id"):
            self.evaluate()
        self.rows.pop()
        self.write()
        with patch.object(LogisticRegression, "fit", side_effect=ConvergenceWarning("bounded run")), \
             self.assertRaisesMessage(ValueError, "did not converge"):
            self.evaluate()
        self.assertFalse(self.output.exists())

    def test_validation_mutation_does_not_change_predictions_or_train_baselines(self):
        before = self.evaluate()
        mapping = {"H": "A", "A": "D", "D": "H"}
        for row in self.rows[9:]:
            row["target_result"] = mapping[row["target_result"]]
        self.write()
        after = self.evaluate()
        for model in ("core_logistic", "elo_logistic"):
            for field in ("predicted_class_distribution", "mean_max_probability", "median_max_probability"):
                self.assertEqual(before["models"][model][field], after["models"][model][field])
        self.assertEqual(before["models"]["frequency"]["train_probabilities"],
                         after["models"]["frequency"]["train_probabilities"])
        self.assertEqual(before["models"]["majority"]["train_majority_class"],
                         after["models"]["majority"]["train_majority_class"])

    def test_schema_and_feature_leakage_guards(self):
        for header in (COLUMNS + (COLUMNS[0],), tuple(n for n in COLUMNS if n != "target_result"),
                       COLUMNS[::-1], COLUMNS + ("unknown",)):
            self.write(header)
            with self.assertRaises(ValueError):
                self.evaluate()
        self.write()
        for leaked in ("target_result", "match_id"):
            with patch.object(service, "get_feature_profile", return_value=(*self.core[:-1], leaked)), \
                 self.assertRaises(ValueError):
                self.evaluate()

    def test_numeric_quality_all_null_and_constants(self):
        feature = self.core[3]
        for value in ("not-numeric", "inf", "NaN"):
            original = self.rows[0][feature]
            self.rows[0][feature] = value
            self.write()
            with self.assertRaisesMessage(ValueError, "CORE feature"):
                self.evaluate()
            self.rows[0][feature] = original
        for row in self.rows[:9]:
            row[feature] = ""
        self.write()
        with patch.object(service, "make_pipeline") as factory, self.assertRaisesMessage(ValueError, "All-null train features"):
            self.evaluate()
        factory.assert_not_called()
        for row in self.rows[:9]:
            row[feature] = 7
        for row in self.rows[9:]:
            row[feature] = ""
        self.write()
        report = self.evaluate()
        self.assertIn(feature, report["data_quality"]["train"]["constant_features"])
        self.assertIn(feature, report["data_quality"]["validation"]["all_null_features"])
        self.assertEqual(report["data_quality"]["validation"]["rows_with_any_missing_core_feature"], 9)
        self.assertEqual(report["models"]["core_logistic"]["feature_count"], 130)

    def test_probability_order_validation_brier_and_log_loss(self):
        p = service.ordered_probabilities([[0.1, 0.2, 0.7]], ["A", "D", "H"])
        np.testing.assert_allclose(p, [[0.7, 0.2, 0.1]])
        self.assertAlmostEqual(service.multiclass_brier(["H"], p), 0.14)
        self.assertAlmostEqual(service.probability_metrics(["H"], p)["log_loss"], -np.log(0.7))
        self.assertEqual(service.multiclass_brier(["H", "D", "A"], np.eye(3)), 0)
        self.assertAlmostEqual(service.multiclass_brier(["H"], [[0, 0, 1]]), 2)
        for p in ([[np.nan, 0, 1]], [[np.inf, 0, 0]], [[.3, .3, .3]], [[-1, 1, 1]], [[1, 0]], []):
            with self.subTest(p=p), self.assertRaises(ValueError):
                service.validate_probabilities(p)

    def test_calibration_fixture_bin_edges_and_ece(self):
        p = np.array([[.4, .3, .3], [.5, .25, .25], [.9, .05, .05], [1, 0, 0]])
        diagnostics = service.calibration_diagnostics(["H", "A", "H", "A"], p)
        self.assertEqual([b["count"] for b in diagnostics["bins"]], [0, 1, 1, 0, 0, 0, 2])
        self.assertAlmostEqual(diagnostics["ece"], .6/4 + .5/4 + .45/2)
        self.assertAlmostEqual(diagnostics["bins"][-1]["calibration_gap"], -.45)
        self.assertEqual(diagnostics, service.calibration_diagnostics(["H", "A", "H", "A"], p))
        self.assertEqual(sum(b["coverage"] for b in diagnostics["bins"]), 1)

    def test_thresholds_low_support_partial_classes_and_delta_direction(self):
        p = np.array([[.4, .3, .3], [.5, .25, .25], [.9, .05, .05]])
        table = service.confidence_table(["H", "D", "A"], p)
        self.assertEqual(tuple(r["threshold"] for r in table),
                         (.40, .45, .50, .55, .60, .65, .70, .75, .80, .85, .90))
        self.assertEqual(table[0]["predictions_count"], 3)
        self.assertEqual(table[-1]["predictions_count"], 1)
        self.assertIsNone(table[-1]["balanced_accuracy"])
        self.assertTrue(all(r["low_support"] for r in table))
        empty = service.confidence_table(["H"], [[.4, .3, .3]])[-1]
        self.assertEqual(empty["predictions_count"], 0)
        self.assertIsNone(empty["accuracy"])
        self.assertEqual(empty["predicted_class_distribution"], dict(H=0, D=0, A=0))
        for n, low in ((199, True), (200, False)):
            row = service.confidence_table(["H"] * n, np.tile([.9, .05, .05], (n, 1)))[-1]
            self.assertEqual(row["low_support"], low)
        core = dict(accuracy=.6, balanced_accuracy=.5, log_loss=.8, brier=.4)
        elo = dict(accuracy=.5, balanced_accuracy=.4, log_loss=.9, brier=.5)
        self.assertTrue(all(v > 0 for v in service.core_value_delta(core, elo).values()))

    def test_command_json_console_no_test_options_and_no_overwrite(self):
        stdout = io.StringIO()
        call_command("evaluate_global_1x2", dataset=str(self.dataset), output=str(self.output),
                     stdout=stdout, **self.bounds)
        report = json.loads(self.output.read_text())
        self.assertEqual(report["profile"], "core_v1")
        for text in ("MAGICSCORE GLOBAL 1X2 BASELINE", "CORE vs ELO", "CONFIDENCE / COVERAGE",
                     "CALIBRATION", "PROVISIONAL RESEARCH RESULT", "DATA QUALITY"):
            self.assertIn(text, stdout.getvalue())
        with self.assertRaises(CommandError):
            call_command("evaluate_global_1x2", dataset=str(self.dataset), output=str(self.output), **self.bounds)
        for option in ("--test-from", "--test-to", "--test-size"):
            with self.assertRaises(CommandError):
                call_command("evaluate_global_1x2", option, "2025-01-01", dataset=str(self.dataset), **self.bounds)
        with self.assertRaises(CommandError):
            call_command("evaluate_global_1x2", dataset=str(self.dataset), output=str(self.output.with_suffix('.joblib')), **self.bounds)
