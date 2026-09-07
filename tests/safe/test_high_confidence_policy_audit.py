"""Synthetic CSV only; SimpleTestCase denies DB, sockets/DNS blocked by fixture."""
import hashlib
import io
import json
from unittest.mock import patch

import numpy as np
import pandas as pd
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase

from predictions.services import global_1x2_baseline as baseline
from predictions.services import high_confidence_policy_audit as service
from predictions.management.commands.audit_global_1x2_policy import Command
from tests.safe import test_global_1x2_baseline as baseline_tests


class PolicyAuditTests(SimpleTestCase):
    write = baseline_tests.GlobalBaselineTests.write

    def setUp(self):
        baseline_tests.GlobalBaselineTests.setUp(self)
        for i, row in enumerate(self.rows):
            row.update(tournament_id=1+i % 2, tournament_name=f"League {1+i % 2}",
                       home_team_id=1, away_team_id=2+i % 3, home_team="Home",
                       away_team=f"Away {2+i % 3}")
        self.write()

    def fixture(self):
        # All boundaries, all error types, H/D/A selections and one unselected row.
        confidence = np.array([.75, .7999, .80, .8499, .85, .8999, .90, 1., .7499])
        predicted = np.array([0, 0, 2, 2, 1, 1, 0, 2, 0])
        p = np.repeat(((1-confidence)/2)[:, None], 3, axis=1)
        p[np.arange(9), predicted] = confidence
        frame = pd.DataFrame(dict(match_id=np.arange(101, 110),
            start_timestamp=pd.to_datetime(["2024-02-01T00:30:00+01:00", "2024-02-01T00:00:00Z",
                "2024-04-01T00:00:00Z", "2024-06-01T00:00:00Z", "2024-07-01T00:00:00Z",
                "2024-09-01T00:00:00Z", "2024-10-01T00:00:00Z", "2024-12-01T00:00:00Z",
                "2024-12-02T00:00:00Z"], utc=True, format="ISO8601"),
            target_result=["D", "A", "D", "H", "H", "A", "H", "A", "H"],
            home_prior_matches=[0, 4, 5, 6, 7, 8, 9, 10, 11], away_prior_matches=[5]*9,
            tournament_id=[1]*6+[2]*3, tournament_name=["One"]*6+["Two"]*3,
            home_team_id=[1]*9, away_team_id=[2]*6+[3]*3,
            home_team=["One"]*9, away_team=["Two"]*6+["Three"]*3))
        # Low confidence Elo on selected rows; high confidence only on excluded row.
        elo = np.tile([.34, .33, .33], (9, 1))
        elo[-1] = [.99, .005, .005]
        return frame, p, elo

    def test_fixed_selection_aggregations_and_exact_elo_rows(self):
        frame, p, elo = self.fixture()
        with patch.object(baseline, "history_masks", wraps=baseline.history_masks) as history:
            report = service.diagnostics(frame, p, elo)
        history.assert_called_once_with(frame)
        self.assertEqual(service.THRESHOLD, .75)
        o = report["overall"]
        self.assertEqual((o["selected"], o["correct"], o["incorrect"]), (8, 2, 6))
        self.assertEqual(o["coverage"], 8/9)
        self.assertEqual(o["min_confidence"], .75)
        self.assertEqual(len(report["monthly"]), 12)
        self.assertEqual(report["monthly"][0]["selected"], 1)  # UTC January
        self.assertEqual([r["selected"] for r in report["quarterly"]], [2]*4)
        self.assertEqual(sum(r["selected"] for r in report["monthly"]), 8)
        self.assertEqual(sum(report["actual_classes"].values()), 8)
        self.assertEqual(sum(r["selected_count"] for r in report["predicted_classes"].values()), 8)
        self.assertEqual(np.sum(report["selected_confusion_matrix"]), 8)
        self.assertEqual([r["n"] for r in report["confidence_bands"]], [2]*4)
        competitions = report["competitions"]
        self.assertEqual([r["selected"] for r in competitions["top_20"]], [6, 2])
        self.assertEqual(competitions["concentration"], dict(represented=2, largest_share=.75, top_5_share=1., top_10_share=1.))
        self.assertTrue(all(r["low_support"] for r in competitions["top_20"]))
        self.assertEqual(report["teams"]["total_involvements"], 16)
        self.assertEqual([r["selected_match_count"] for r in report["teams"]["top_20"]], [8, 6, 2])
        self.assertEqual(report["teams"]["concentration"], dict(represented=3, largest_share=1., top_5_share=2., top_10_share=2.))
        self.assertEqual(report["history_segments"]["cold_limited_history"]["selected"], 2)
        self.assertEqual(report["history_segments"]["mature_history"]["selected"], 6)
        comparison = report["elo_same_selection"]
        self.assertEqual(comparison["elo_accuracy"], 3/8)
        self.assertEqual(comparison["delta_accuracy"], -1/8)
        self.assertEqual(comparison["selected_match_ids_sha256"], hashlib.sha256(
            "\n".join(map(str, range(101, 109))).encode("ascii")).hexdigest())
        self.assertAlmostEqual(report["calibration"]["calibration_gap"], .25-p[:8].max(axis=1).mean())
        self.assertEqual([r["count"] for r in report["errors"]["types"]], [1]*6)
        self.assertAlmostEqual(sum(r["share_of_errors"] for r in report["errors"]["types"]), 1.)
        self.assertEqual(json.loads(json.dumps(report, allow_nan=False)), report)
        summary = report["monthly_summary"]
        self.assertEqual(summary["weighted_annual_accuracy"], .25)
        self.assertEqual(summary["months_ge_080"], 2)
        self.assertEqual(summary["months_lt_070"], 6)
        self.assertEqual(summary["months_selected_lt_200"], 12)

    def test_wilson_known_fixture_and_empty_selection(self):
        interval = service.wilson(80, 100)
        self.assertAlmostEqual(interval["lower"], .7111708344)
        self.assertAlmostEqual(interval["upper"], .8666330667)
        self.assertAlmostEqual(service.wilson(0, 10)["lower"], 0.)
        self.assertAlmostEqual(service.wilson(10, 10)["upper"], 1.)
        frame, p, elo = self.fixture()
        r = service.diagnostics(frame, np.tile([.34, .33, .33], (9, 1)), elo)
        self.assertEqual(r["overall"]["selected"], 0)
        self.assertIsNone(r["overall"]["accuracy"])
        self.assertEqual(r["overall"]["wilson_95"], dict(lower=None, upper=None))
        json.dumps(r, allow_nan=False)

    def test_command_guards_before_loading_and_no_threshold_option(self):
        parser = Command().create_parser("manage.py", "audit_global_1x2_policy")
        self.assertFalse(any("threshold" in option for action in parser._actions for option in action.option_strings))
        with self.assertRaises(TypeError):
            call_command("audit_global_1x2_policy", dataset=str(self.dataset), threshold=.74, **self.bounds)
        with patch.object(baseline, "load_splits") as loader:
            with self.assertRaisesMessage(CommandError, "Final test is locked"):
                call_command("audit_global_1x2_policy", dataset=str(self.dataset), output=str(self.output),
                             **(self.bounds | dict(validation_to="2025-01-01")))
            with self.assertRaisesMessage(ValueError, "full VALIDATION 2024"):
                service.audit(self.dataset, **(self.bounds | dict(validation_to="2024-11-30")))
            loader.assert_not_called()

    def test_end_to_end_exact_shared_fit_once_each_json_no_model_artifacts(self):
        with patch.object(baseline, "fit_probabilities", wraps=baseline.fit_probabilities) as fitter, \
             patch.object(baseline, "confidence_table", side_effect=AssertionError("No threshold scan")), \
             patch("joblib.dump", side_effect=AssertionError("No model artifact")), \
             patch("pickle.dump", side_effect=AssertionError("No model artifact")):
            output = io.StringIO()
            call_command("audit_global_1x2_policy", dataset=str(self.dataset), output=str(self.output),
                         stdout=output, **self.bounds)
        self.assertEqual(fitter.call_count, 2)
        self.assertEqual([c.args[3] for c in fitter.call_args_list], ["elo_logistic", "core_logistic"])
        self.assertIs(fitter.call_args_list[0].args[1], fitter.call_args_list[1].args[1])
        report = json.loads(self.output.read_text())
        self.assertEqual(report["policy"]["threshold"], .75)
        self.assertEqual(report["status"], "CANDIDATE_POLICY_ROBUSTNESS_AUDIT")
        self.assertFalse(report["final_test"]["evaluated"])
        self.assertEqual({p.name for p in self.output.parent.iterdir()}, {"input.csv", "report.json"})
        self.assertIn("MAGICSCORE HIGH-CONFIDENCE ROBUSTNESS AUDIT", output.getvalue())
        with self.assertRaises(CommandError):
            call_command("audit_global_1x2_policy", dataset=str(self.dataset), output=str(self.output), **self.bounds)

    def test_metadata_alignment_after_sort_and_missing_metadata_rejected(self):
        self.rows[9]["start_timestamp"] = "2024-12-31T00:00:00Z"
        self.write()
        _, valid, _ = baseline.load_splits(self.dataset, baseline.date_intervals(**self.bounds), self.core)
        frame = service.attach_metadata(self.dataset, valid)
        self.assertEqual(frame.iloc[-1].match_id, 10)
        self.assertEqual(frame.iloc[-1].tournament_id, 2)
        self.rows[9]["home_team_id"] = ""
        self.write()
        with self.assertRaisesMessage(ValueError, "canonical home_team_id"):
            service.attach_metadata(self.dataset, valid)

    def test_all_months_and_top_twenty_do_not_truncate_concentration(self):
        frame, p, elo = self.fixture()
        frame = pd.concat([frame.iloc[:1]] * 24, ignore_index=True)
        frame["match_id"] = np.arange(1, 25)
        frame["start_timestamp"] = pd.to_datetime(
            [f"2024-{m:02d}-01T00:00:00Z" for m in range(1, 13)] * 2, utc=True)
        frame["tournament_id"] = np.arange(1, 25)
        frame["home_team_id"] = np.arange(1, 25)
        frame["away_team_id"] = np.arange(25, 49)
        report = service.diagnostics(frame, np.tile(p[0], (24, 1)), np.tile(elo[0], (24, 1)))
        self.assertEqual([r["selected"] for r in report["monthly"]], [2]*12)
        self.assertEqual([r["selected"] for r in report["quarterly"]], [6]*4)
        self.assertEqual(len(report["competitions"]["top_20"]), 20)
        self.assertEqual(report["competitions"]["concentration"],
                         dict(represented=24, largest_share=1/24, top_5_share=5/24, top_10_share=10/24))
        self.assertEqual(len(report["teams"]["top_20"]), 20)
        self.assertEqual(report["teams"]["concentration"]["represented"], 48)
        self.assertEqual(report["teams"]["total_involvements"], 48)

    def test_history_boundary_exact_shared_semantics_and_immutable_predictions(self):
        frame, p, elo = self.fixture()
        frame["home_prior_matches"] = 5
        frame["away_prior_matches"] = [4, 5, 6, 4, 5, 6, 4, 5, 6]
        masks = baseline.history_masks(frame)
        np.testing.assert_array_equal(masks["cold_limited_history"], [True, False, False]*3)
        np.testing.assert_array_equal(masks["mature_history"], ~masks["cold_limited_history"])
        p.setflags(write=False)
        elo.setflags(write=False)
        before = p.copy()
        report = service.diagnostics(frame, p, elo)
        np.testing.assert_array_equal(before, p)
        self.assertEqual(report["history_segments"]["cold_limited_history"]["selected"], 3)
        self.assertEqual(report["history_segments"]["mature_history"]["selected"], 5)
