"""Forward-only validation; no Django required, no historical backfill."""
import unittest
from datetime import timedelta, timezone

from predictions.services.model_arena import independent_shot_xg_forward as fw
from predictions.test_independent_shot_xg_v1 import BASE, dateset


def build():
    history, _ = dateset()
    frozen_at = BASE + timedelta(days=107)
    model, past, reasons = fw.trained_model(history, frozen_at)
    if model is None:
        raise AssertionError("Synthetic training fixture must fit")
    model["model_sha256"] = "frozen-unit-test"
    future = [
        {"id": 91001, "kickoff": frozen_at+timedelta(days=1),
         "home_id": 1, "away_id": 2, "tournament_id": 17},
        {"id": 91002, "kickoff": frozen_at+timedelta(days=2),
         "home_id": 2, "away_id": 3, "tournament_id": 17},
    ]
    return history, model, past, frozen_at, future


class ForwardShotXgTests(unittest.TestCase):
    def test_today_fit_permits_backfilled_past_but_never_backtests(self):
        history, model, past, now, future = build()
        self.assertGreater(model["training_rows"], 160)
        self.assertEqual(model["mode"], "prospective_only")
        self.assertIs(model["promotion_allowed"], False)
        self.assertEqual(len(past), model["training_rows"])
        self.assertIn("training_digest", model)

    def test_future_predictions_from_two_independent_goal_distributions(self):
        history, model, past, now, future = build()
        forecasts, skipped = fw.forward_predictions(future, past, model, now)
        self.assertEqual(skipped, {})
        self.assertEqual(len(forecasts), 2)
        for f in forecasts:
            self.assertLess(now.isoformat(), f["kickoff"])
            p = f["shot_proxy"]
            self.assertAlmostEqual(p["H"]+p["D"]+p["A"], 1.0)
            self.assertTrue(0.0 < p["OU25"] < 1.0)
            self.assertTrue(0.0 < p["BTTS"] < 1.0)
            self.assertFalse(f["betting_allowed"])
            self.assertEqual(f["status"], "FROZEN_RESEARCH_PREDICTION")

    def test_current_fixture_statistic_never_changes_its_pre_match_forecast(self):
        history, model, past, now, future = build()
        earlier, _ = fw.forward_predictions(future, past, model, now)
        # A target-match result appearing in the table afterwards must not
        # enter a forecast with decision_asof before that match.
        leaking = dict(past[-1])
        leaking.update({
            "id": future[0]["id"], "kickoff": future[0]["kickoff"],
            "updated_at": future[0]["kickoff"]+timedelta(hours=1),
            "result_updated_at": future[0]["kickoff"]+timedelta(hours=1),
            "home_id": 1, "away_id": 2, "home_goals": 30,
            "home_shots": 60, "home_shots_on_goal": 50,
            "home_shots_inside_box": 55
        })
        now_actual, _ = fw.forward_predictions(future, past+[leaking], model, now)
        self.assertEqual(earlier, now_actual)

    def test_unavailable_team_history_skips_without_synthetic_defaults(self):
        history, model, past, now, future = build()
        missing = [{**future[0], "tournament_id": 999999}]
        forecasts, reasons = fw.forward_predictions(missing, past, model, now)
        self.assertEqual(forecasts, [])
        self.assertEqual(reasons.get("insufficient_team_or_league_history"), 1)

    def test_duplicates_fail_closed_and_modified_stats_not_in_prior_history(self):
        history, model, past, now, future = build()
        with self.assertRaisesRegex(ValueError, "duplicate future match"):
            fw.forward_predictions(future+future[:1], past, model, now)
        with self.assertRaisesRegex(ValueError, "duplicate canonical match"):
            fw.training_set(history+history[:1], now)
        changed = [dict(e) for e in history]
        changed[0]["updated_at"] = now+timedelta(minutes=1)
        new_history, causes = fw.training_set(changed, now)
        self.assertEqual(len(new_history), len(past)-1)
        self.assertGreater(causes["late_or_not_final_at_freeze"], 0)

    def test_no_betting_promotion_or_unsafe_model(self):
        history, model, past, now, future = build()
        unsafe = {**model, "promotion_allowed": True}
        with self.assertRaisesRegex(ValueError, "unsafe model freeze"):
            fw.forward_predictions(future, past, unsafe, now)


if __name__ == "__main__":
    unittest.main()
