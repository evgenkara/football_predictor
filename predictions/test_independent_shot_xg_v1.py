"""Pure synthetic unit tests for independent aggregate-shot xG proxy."""
import unittest
from datetime import datetime, timedelta, timezone
from math import isclose

from predictions.services.model_arena import independent_shot_xg_v1 as shot

BASE = datetime(2026, 1, 1, tzinfo=timezone.utc)


def event(idx, *, day=0, shots=12, on=5, box=6, updated_hours=18):
    kickoff = BASE+timedelta(days=day, hours=12, minutes=idx % 20)
    return {"id": idx, "kickoff": kickoff,
            "updated_at": kickoff+timedelta(hours=updated_hours),
            "result_updated_at": kickoff+timedelta(hours=updated_hours),
            "home_id": idx%6+1, "away_id": (idx+1)%6+1,
            "tournament_id": 17,
            "home_goals": 2 if idx%4 else 1,
            "away_goals": 1 if idx%3 else 0,
            "home_shots": shots, "away_shots": shots-3,
            "home_shots_on_goal": on, "away_shots_on_goal": 3,
            "home_shots_inside_box": box, "away_shots_inside_box": 4}


def dateset():
    events = []
    matches = []
    for day in range(105):
        for j in range(5):
            idx = day*5+j+1
            e = event(idx, day=day)
            events.append(e)
            matches.append({k: e[k] for k in
                ("id", "kickoff", "home_id", "away_id", "tournament_id",
                 "home_goals", "away_goals")})
    return events, matches


class IndependentXgTests(unittest.TestCase):
    def test_overlap_does_not_double_count_shots(self):
        x = shot.shot_features(10, 6, 8)
        self.assertEqual(len(x), 4)
        self.assertAlmostEqual(x[2], .6)
        self.assertAlmostEqual(x[3], .8)
        self.assertFalse(shot.valid_event(event(1, on=20)))
        self.assertFalse(shot.valid_event(event(1, box=20)))

    def test_poisson_distribution_coherent_all_markets(self):
        p = shot.score_distribution(1.8, 1.1)
        self.assertAlmostEqual(p["H"]+p["D"]+p["A"], 1, places=10)
        self.assertGreater(p["OU25"], 0)
        self.assertLess(p["OU25"], 1)
        self.assertGreater(p["BTTS"], 0)
        self.assertLess(p["BTTS"], 1)
        self.assertAlmostEqual(
            shot.result_metrics({"H": 1., "D": 0., "A": 0.,
                                 "OU25": 1., "BTTS": 0.}, 2, 0)["rps"], 0.0)

    def test_rps_penalizes_opposite_more_than_draw(self):
        pwin = {"H": .85, "D": .10, "A": .05, "OU25": .6, "BTTS": .4}
        draw = shot.result_metrics(pwin, 1, 1)["rps"]
        away = shot.result_metrics(pwin, 0, 1)["rps"]
        self.assertGreater(away, draw)

    def test_availability_excludes_delayed_or_revised_statistics(self):
        e = event(1)
        asof = e["kickoff"]+timedelta(hours=73)
        self.assertTrue(shot.observed_before(e, asof))
        e["updated_at"] = asof+timedelta(days=1)
        self.assertFalse(shot.observed_before(e, asof))
        e["updated_at"] = e["kickoff"]+timedelta(hours=18)
        e["result_updated_at"] = asof+timedelta(days=1)
        self.assertFalse(shot.observed_before(e, asof))

    def test_fitted_proxy_uses_only_training_data(self):
        events, matches = dateset()
        train = BASE+timedelta(days=60)
        beta = shot.fit_proxy(events, as_of=train)
        self.assertIsNotNone(beta)
        events[-1]["home_goals"] = 7
        other = shot.fit_proxy(events, as_of=train)
        self.assertEqual(beta, other)

    def test_historic_team_profiles_only_and_goals_baseline(self):
        events, matches = dateset()
        target = matches[-1]
        asof = target["kickoff"]-timedelta(hours=24)
        beta = shot.fit_proxy(events, as_of=BASE+timedelta(days=60))
        a = shot.goals_lambdas(target, events, beta, as_of=asof)
        b = shot.goals_lambdas(target, events, beta, as_of=asof, source="goals")
        self.assertIsNotNone(a)
        self.assertIsNotNone(b)
        # Target match full-time statistics must never affect its forecast.
        events[-1]["home_shots"] = 30
        events[-1]["home_shots_inside_box"] = 20
        events[-1]["home_goals"] = 8
        self.assertEqual(a, shot.goals_lambdas(target, events, beta, as_of=asof))

    def test_genuine_temporal_holdout_and_comparative_metrics(self):
        events, matches = dateset()
        report = shot.make_predictions(
            matches, events, train_cutoff=BASE+timedelta(days=60),
            test_cutoff=BASE+timedelta(days=85))
        self.assertNotIn("error", report, report)
        self.assertGreater(report["fit_n"], 160)
        self.assertGreater(report["validation"], 40)
        self.assertGreater(report["test"], 40)
        self.assertIn(report["weight_from_validation"], shot.WEIGHTS)
        for key in ("shot", "goals", "selected"):
            self.assertGreater(report[key]["n"], 0)
            self.assertGreaterEqual(report[key]["rps"], 0)
            self.assertGreaterEqual(report[key]["log_loss"], 0)
        self.assertEqual(report["market"]["n"], 0)

    def test_sparse_history_refuses_model(self):
        events = [event(i, day=i) for i in range(10)]
        self.assertIsNone(shot.fit_proxy(events, as_of=BASE+timedelta(days=30)))
        self.assertEqual(shot.make_predictions([], events,
                         train_cutoff=BASE+timedelta(days=30),
                         test_cutoff=BASE+timedelta(days=60))["error"],
                         "insufficient_timed_training_stats")


if __name__ == "__main__":
    unittest.main()
