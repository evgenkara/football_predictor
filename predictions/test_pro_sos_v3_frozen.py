"""Fixed SOS v3 contract: future results cannot refit alpha or prior."""
from datetime import datetime, timedelta, timezone

from django.test import SimpleTestCase

from predictions.services.pro_sos_v3_frozen import (
    FORWARD_START, PRIOR_END_EXCLUSIVE, WEIGHT,
    build_lock, evaluate_frozen, lock_digest, validate_lock,
)


def _history():
    start = datetime(2026, 6, 1, tzinfo=timezone.utc)
    return [
        {
            "id": day * 12 + n + 1,
            "kickoff": start + timedelta(days=day, minutes=n * 10),
            "home_score": (day + n) % 4,
            "away_score": (day + n * 2) % 3,
        }
        for day in range(90)
        for n in range(12)
    ]


def _future(days=20, per_day=18):
    rows = []
    for day in range(days):
        for n in range(per_day):
            ts = FORWARD_START + timedelta(days=day, minutes=n * 10)
            rows.append({
                "id": day * per_day + n + 1,
                "match_id": day * per_day + n + 1,
                "kickoff": ts,
                "generated_at": ts - timedelta(hours=2),
                "data_cutoff": ts - timedelta(hours=3),
                "artifact_fit_cutoff": datetime(2026, 8, 1, tzinfo=timezone.utc),
                "home_score": (day + n) % 4,
                "away_score": (day + 2 * n) % 3,
                "p_home": 0.49,
                "p_draw": 0.27,
                "p_away": 0.24,
                "sos_lambda_home": 1.55,
                "sos_lambda_away": 1.10,
                "match__tournament_id": n % 6 + 1,
            })
    return rows


class FixedSosV3Tests(SimpleTestCase):
    def test_lock_uses_only_precalibration_history(self):
        lock = build_lock(_history())
        self.assertEqual(lock["sos_joint_weight"], WEIGHT)
        self.assertEqual(lock["prior_end_exclusive_utc"],
                         PRIOR_END_EXCLUSIVE.isoformat())
        self.assertEqual(lock["historical_n"], 90 * 12)
        self.assertEqual(validate_lock(lock), lock)
        with self.assertRaises(ValueError):
            build_lock(_history() + [{
                "id": 99999, "kickoff": PRIOR_END_EXCLUSIVE,
                "home_score": 1, "away_score": 1,
            }])

    def test_prior_not_refit_from_new_results(self):
        lock = build_lock(_history())
        original = evaluate_frozen(_future(), lock)
        self.assertEqual(original["status"], "SHADOW_ONLY")
        self.assertFalse(original["auto_publish"])
        self.assertEqual(original["weight_selection"], "FROZEN_NO_REFIT")
        self.assertEqual(original["sos_joint_weight"], 0.75)
        self.assertEqual(original["settled_matches"], 360)
        self.assertEqual(original["active_utc_days"], 20)
        self.assertEqual(original["metrics"]["btts"]["n"], 360)
        shifted = _future()
        for row in shifted:
            row["home_score"], row["away_score"] = 0, 0
        changed = evaluate_frozen(shifted, lock)
        self.assertEqual(original["frozen_lock_sha256"],
                         changed["frozen_lock_sha256"])
        self.assertEqual(lock_digest(lock), original["frozen_lock_sha256"])
        self.assertNotEqual(original["metrics"]["btts"]["delta"],
                            changed["metrics"]["btts"]["delta"])
        self.assertEqual(changed["sos_joint_weight"], 0.75)

    def test_low_coverage_is_not_qualified(self):
        outcome = evaluate_frozen(_future(days=3), build_lock(_history()))
        self.assertEqual(outcome["status"], "COLLECTING_NEW_MATCHES")
        self.assertFalse(outcome["auto_publish"])
        self.assertTrue(all(
            v["evidence"] == "INSUFFICIENT_EVIDENCE"
            for v in outcome["metrics"].values()
        ))

    def test_one_fixture_one_score_and_no_old_matches(self):
        future = _future(days=3)
        future.append(dict(future[0], id=999999))
        old = dict(future[1], id=999998, match_id=999998,
                   kickoff=FORWARD_START - timedelta(days=1))
        future.append(old)
        out = evaluate_frozen(future, build_lock(_history()))
        self.assertEqual(out["settled_matches"], 54)
        self.assertEqual(out["duplicate_snapshots_skipped"], 1)
        self.assertEqual(out["rejected_snapshots"], 1)

    def test_refuses_postfreeze_model_refit_and_after_kickoff_data(self):
        fresh = _future(days=2)
        fresh[0]["artifact_fit_cutoff"] = FORWARD_START + timedelta(days=1)
        fresh[1]["data_cutoff"] = fresh[1]["kickoff"] + timedelta(minutes=1)
        fresh[2]["generated_at"] = fresh[2]["kickoff"] + timedelta(minutes=1)
        result = evaluate_frozen(fresh, build_lock(_history()))
        self.assertEqual(result["settled_matches"], len(fresh) - 3)
        self.assertEqual(result["rejected_snapshots"], 3)

    def test_lock_rejects_manual_weight_or_cutoff_mutation(self):
        lock = build_lock(_history())
        for key, tampered in (
            ("sos_joint_weight", .50),
            ("prior_end_exclusive_utc", FORWARD_START.isoformat()),
            ("mean_home_goals", float("nan")),
            ("historical_n", 4),
        ):
            bad = dict(lock, **{key: tampered})
            with self.assertRaises(ValueError):
                validate_lock(bad)

    def test_order_of_prospective_rows_does_not_change_result(self):
        rows = _future(days=16)
        lock = build_lock(_history())
        self.assertEqual(evaluate_frozen(rows, lock),
                         evaluate_frozen(list(reversed(rows)), lock))
