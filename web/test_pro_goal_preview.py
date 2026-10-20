"""PRO experimental probabilities are explicitly unqualified and pre-match only."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from django.test import SimpleTestCase

from web.services.pro_goal_preview import goal_preview


class ProGoalPreviewTests(SimpleTestCase):
    def setUp(self):
        self.kickoff = datetime(2026, 10, 22, 19, tzinfo=timezone.utc)
        self.match = SimpleNamespace(pk=123, start_timestamp=self.kickoff)
        self.snapshot = SimpleNamespace(
            match_id=123, kickoff=self.kickoff,
            generated_at=self.kickoff - timedelta(hours=2),
            data_cutoff=self.kickoff - timedelta(hours=3),
            artifact_fit_cutoff=self.kickoff - timedelta(days=50),
            p_home=.51, p_draw=.26, p_away=.23,
            sos_lambda_home=1.6, sos_lambda_away=1.1,
        )
        self.as_of = self.kickoff - timedelta(hours=1)

    def test_all_market_probabilities_share_one_pre_match_distribution(self):
        preview = goal_preview(self.snapshot, self.match, as_of=self.as_of)
        self.assertEqual(preview["status"], "SHADOW_NOT_QUALIFIED")
        self.assertTrue(preview["is_experimental"])
        self.assertEqual(preview["source"], "SAVED_SOS_PREMATCH_COMPONENT")
        self.assertEqual(len(preview["exact_score_top5"]), 5)
        self.assertEqual(len(preview["totals"]), 3)
        self.assertEqual(len(preview["team_total_rows"]), 3)
        self.assertEqual(
            [x["label"] for x in preview["team_total_rows"]],
            ["0.5", "1.5", "2.5"],
        )
        for index, row in enumerate(preview["team_total_rows"]):
            self.assertAlmostEqual(row["home"], preview["home_totals"][index]["over"])
            self.assertAlmostEqual(row["away"], preview["away_totals"][index]["over"])
        self.assertAlmostEqual(preview["btts_yes"] + preview["btts_no"], 1)
        for row in preview["totals"]:
            self.assertAlmostEqual(row["over"] + row["under"], 1)
        self.assertEqual(preview["one_x_two"]["home"], .51)

    def test_fail_closed_on_after_kickoff_or_retimed_fixture(self):
        self.snapshot.generated_at = self.kickoff + timedelta(seconds=1)
        self.assertIsNone(goal_preview(self.snapshot, self.match, as_of=self.kickoff + timedelta(hours=2)))
        self.snapshot.generated_at = self.kickoff - timedelta(hours=2)
        self.match.start_timestamp += timedelta(minutes=15)
        self.assertIsNone(goal_preview(self.snapshot, self.match, as_of=self.as_of))

    def test_fail_closed_on_after_prediction_data_or_invalid_lambda(self):
        self.snapshot.data_cutoff = self.kickoff
        self.assertIsNone(goal_preview(self.snapshot, self.match, as_of=self.as_of))
        self.snapshot.data_cutoff = self.kickoff - timedelta(hours=3)
        self.snapshot.sos_lambda_home = None
        self.assertIsNone(goal_preview(self.snapshot, self.match, as_of=self.as_of))

    def test_never_uses_future_or_unknown_prediction(self):
        self.assertIsNone(goal_preview(None, self.match, as_of=self.as_of))
        self.snapshot.generated_at = self.as_of + timedelta(seconds=1)
        self.assertIsNone(goal_preview(self.snapshot, self.match, as_of=self.as_of))
