"""Causally locked, paired 28-day AD and SOS/AD shadow challengers."""
from datetime import datetime, timedelta, timezone

from django.test import SimpleTestCase

from predictions.services.pro_goal_challengers import (
    BENCHMARK, CHALLENGERS, END_EXCLUSIVE, START,
    evaluate_goal_challengers,
)
from predictions.services.pro_sos_v3_frozen import (
    build_lock, lock_digest,
)


def history():
    first = datetime(2026, 6, 1, tzinfo=timezone.utc)
    return [
        {"id": i + 1,
         "kickoff": first + timedelta(days=i // 20, minutes=(i % 20) * 5),
         "home_score": (i // 3) % 5,
         "away_score": (i // 7) % 4}
        for i in range(90 * 20)
    ]


def forward(days=20, count_per_day=18):
    rows = []
    for day in range(days):
        for n in range(count_per_day):
            timestamp = START + timedelta(days=day, minutes=n * 5)
            idx = day * count_per_day + n + 1
            rows.append({
                "id": idx,
                "match_id": idx,
                "kickoff": timestamp,
                "generated_at": timestamp - timedelta(hours=3),
                "data_cutoff": timestamp - timedelta(hours=4),
                "artifact_fit_cutoff": datetime(2026, 9, 1, tzinfo=timezone.utc),
                "home_score": (day + n) % 4,
                "away_score": (day + 2 * n) % 3,
                "match__tournament_id": n % 6 + 1,
                "p_home": .49, "p_draw": .27, "p_away": .24,
                "sos_lambda_home": 1.65, "sos_lambda_away": 1.07,
                "ad_lambda_home": 1.43, "ad_lambda_away": 1.28,
            })
    return rows


class GoalChallengerTests(SimpleTestCase):
    def setUp(self):
        self.lock = build_lock(history())

    def test_two_precommitted_models_without_retraining(self):
        result = evaluate_goal_challengers(forward(), self.lock)
        self.assertEqual(result["status"], "READY_FOR_INDEPENDENT_REVIEW")
        self.assertEqual(result["new_matches"], 360)
        self.assertEqual(result["active_days"], 20)
        self.assertEqual(result["candidates"], list(CHALLENGERS))
        self.assertEqual(result["control"], BENCHMARK)
        self.assertEqual(result["frozen_sos_weight"], .75)
        self.assertEqual(result["frozen_lock_sha256"], lock_digest(self.lock))
        self.assertFalse(result["auto_publish"])
        self.assertFalse(result["auto_select"])
        for model in CHALLENGERS:
            for market in ("btts", "over_2_5", "home_over_1_5",
                           "away_over_0_5", "exact_score"):
                self.assertEqual(result["markets"][model][market]["n"], 360)

    def test_old_visible_matches_never_enter_new_comparison(self):
        rows = forward(days=15)
        old = dict(rows[0], id=10000, match_id=10000)
        old["kickoff"] = START - timedelta(hours=1)
        rows += [old]
        result = evaluate_goal_challengers(rows, self.lock)
        self.assertEqual(result["new_matches"], 15 * 18)
        self.assertEqual(result["forward_start_utc"], START.isoformat())

    def test_partial_month_cannot_choose_champion(self):
        report = evaluate_goal_challengers(
            forward(days=4), self.lock, cutoff=START + timedelta(days=5),
        )
        self.assertEqual(report["status"], "COLLECTING_FORWARD_MATCHES")
        self.assertEqual(report["new_matches"], 72)
        for model in CHALLENGERS:
            for metric in report["markets"][model].values():
                self.assertEqual(metric["evidence"], "INSUFFICIENT_EVIDENCE")

    def test_paired_rows_exclude_postkickoff_and_broken_ad_for_every_model(self):
        rows = forward(days=15)
        rows[0]["ad_lambda_home"] = None
        rows[1]["generated_at"] = rows[1]["kickoff"] + timedelta(minutes=2)
        rows[2]["data_cutoff"] = rows[2]["kickoff"]
        rows[3]["artifact_fit_cutoff"] = START + timedelta(days=1)
        result = evaluate_goal_challengers(rows, self.lock)
        self.assertEqual(result["new_matches"], 15 * 18 - 4)
        self.assertEqual(result["rejected_matches"], 4)
        counts = {
            result["markets"][name]["btts"]["n"] for name in CHALLENGERS
        }
        self.assertEqual(counts, {15 * 18 - 4})

    def test_deduplication_and_order_independence(self):
        rows = forward(days=16)
        rows += [dict(rows[0], id=9999)]
        original = evaluate_goal_challengers(rows, self.lock)
        reordered = evaluate_goal_challengers(list(reversed(rows)), self.lock)
        self.assertEqual(original, reordered)
        self.assertEqual(original["new_matches"], 16 * 18)

    def test_future_results_change_losses_not_frozen_experimental_design(self):
        source = forward(days=16)
        first = evaluate_goal_challengers(source, self.lock)
        mutated = forward(days=16)
        for row in mutated:
            row["home_score"] = row["away_score"] = 0
        second = evaluate_goal_challengers(mutated, self.lock)
        self.assertEqual(first["frozen_lock_sha256"], second["frozen_lock_sha256"])
        self.assertEqual(first["candidates"], second["candidates"])
        self.assertNotEqual(
            first["markets"]["AD_GOALS"]["btts"]["delta"],
            second["markets"]["AD_GOALS"]["btts"]["delta"],
        )

    def test_no_results_until_oct21_and_never_auto_publish(self):
        # The protocol's default cutoff is the *end* of its fixed 28d
        # window; empty coverage then genuinely means insufficient data.
        completed = evaluate_goal_challengers([], self.lock)
        self.assertEqual(completed["status"], "INSUFFICIENT_COVERAGE")
        # Before Oct 21, the same empty cohort is still collecting.
        report = evaluate_goal_challengers(
            [], self.lock, cutoff=START - timedelta(minutes=1),
        )
        self.assertEqual(report["status"], "COLLECTING_FORWARD_MATCHES")
        self.assertEqual(report["new_matches"], 0)
        self.assertFalse(report["auto_publish"])
        self.assertFalse(report["auto_select"])
        self.assertEqual(report["forward_end_exclusive_utc"],
                         END_EXCLUSIVE.isoformat())
