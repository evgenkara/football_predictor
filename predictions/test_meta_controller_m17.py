from copy import deepcopy
import unittest

from predictions.services.model_arena.meta_controller_m17 import (
    CATEGORICAL_FEATURES,
    FEATURES,
    FORBIDDEN_MODEL_COLUMNS,
    NUMERIC_FEATURES,
    _actual_outcome,
    assign_candidate_identities,
    build_report,
    candidate_identity,
    daily_top_k,
    feature_records,
    fit_meta_models,
    odds_gate,
    render_report,
    score_meta_models,
    verify_temporal_splits,
)


def candidate(
    match_id,
    kickoff,
    family,
    outcome,
    hit,
    source_probability,
    market_probability,
    odds,
    split,
):
    source_rank = 1 if source_probability >= 0.5 else 2
    market_rank = 1 if market_probability >= 0.5 else 2
    return {
        "match_id": match_id,
        "kickoff": kickoff,
        "local_date": kickoff[:10],
        "split": split,
        "market_family": family,
        "outcome": outcome,
        "hit": hit,
        "source_model_probability": source_probability,
        "market_probability": market_probability,
        "probability_minus_market": source_probability - market_probability,
        "abs_probability_minus_market": abs(source_probability - market_probability),
        "bookmaker_odds": odds,
        "implied_probability": 1.0 / odds,
        "estimated_ev": source_probability * odds - 1.0,
        "bookmaker_count": 3,
        "league_identity": "England:E0",
        "source_model_identity": "TEST_OOT_SOURCE",
        "source_timing_class": "HIST_MARKET_CLOSING_CAPTURE_TIME_UNAVAILABLE",
        "source_captured_at": None,
        "source_fit_end_exclusive": kickoff[:4] + "-01-01T00:00:00+00:00",
        "source_fit_rows": 100,
        "source_rank": source_rank,
        "market_rank": market_rank,
        "rank_gap": source_rank - market_rank,
        "top_outcome_agreement": int(source_rank == market_rank),
    }


def synthetic_dataset():
    rows = []
    match_id = 1
    for split, year, count in (
        ("TRAIN", 2023, 24),
        ("VALIDATION", 2025, 12),
        ("ARCHIVE_HOLDOUT", 2026, 12),
    ):
        for index in range(count):
            kickoff = f"{year}-03-{index % 20 + 1:02d}T12:00:00+00:00"
            hit = index % 2
            rows.append(candidate(
                match_id, kickoff, "1X2", "H", hit,
                0.62 if hit else 0.42, 0.58 if hit else 0.46, 1.80, split,
            ))
            rows.append(candidate(
                match_id, kickoff, "OU25", "OVER", 1 - hit,
                0.57 if not hit else 0.40, 0.54 if not hit else 0.44, 1.95, split,
            ))
            match_id += 1
    assign_candidate_identities(rows)
    return rows


class MetaControllerM17Tests(unittest.TestCase):
    def test_deterministic_unique_candidate_identity(self):
        row = synthetic_dataset()[0]
        self.assertEqual(candidate_identity(row), candidate_identity(deepcopy(row)))
        duplicate = [deepcopy(row), deepcopy(row)]
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            assign_candidate_identities(duplicate)

    def test_match_and_same_kickoff_split_safety(self):
        rows = synthetic_dataset()
        checks = verify_temporal_splits(rows)
        self.assertTrue(checks["match_split_isolation"])
        same_kickoff = deepcopy(rows[0])
        same_kickoff["match_id"] = 999999
        same_kickoff["split"] = "VALIDATION"
        same_kickoff["candidate_id"] = candidate_identity(same_kickoff)
        with self.assertRaisesRegex(ValueError, "split"):
            verify_temporal_splits(rows + [same_kickoff])

    def test_no_post_kickoff_source_rows(self):
        rows = synthetic_dataset()
        rows[0]["source_captured_at"] = "2023-03-01T13:00:00+00:00"
        with self.assertRaisesRegex(ValueError, "Post-kickoff"):
            verify_temporal_splits(rows)

    def test_base_source_prediction_is_out_of_time(self):
        rows = synthetic_dataset()
        rows[0]["source_fit_end_exclusive"] = "2023-06-01T00:00:00+00:00"
        with self.assertRaisesRegex(ValueError, "base-model fit boundary"):
            verify_temporal_splits(rows)

    def test_odds_gate_boundaries(self):
        row = synthetic_dataset()[0]
        for odds, expected in ((1.3999, False), (1.40, True), (2.4999, True), (2.50, False)):
            row["bookmaker_odds"] = odds
            self.assertEqual(odds_gate(row), expected)

    def test_daily_portfolio_one_pick_per_match(self):
        rows = synthetic_dataset()
        validation = [row for row in rows if row["split"] == "VALIDATION"]
        picks = daily_top_k(validation, "source_model_probability", 20)
        identities = [(row["local_date"], row["match_id"]) for row in picks]
        self.assertEqual(len(identities), len(set(identities)))

    def test_hit_mapping_for_all_included_markets(self):
        home = {"label": "HOME", "home_goals": 2, "away_goals": 1}
        draw = {"label": "DRAW", "home_goals": 1, "away_goals": 1}
        away = {"label": "AWAY", "home_goals": 0, "away_goals": 3}
        self.assertEqual(_actual_outcome("1X2", home), "H")
        self.assertEqual(_actual_outcome("1X2", draw), "D")
        self.assertEqual(_actual_outcome("1X2", away), "A")
        self.assertEqual(_actual_outcome("OU25", home), "OVER")
        self.assertEqual(_actual_outcome("OU25", draw), "UNDER")

    def test_feature_matrix_excludes_target_and_result_columns(self):
        records = feature_records(synthetic_dataset()[:2])
        self.assertEqual(set(records[0]), set(FEATURES))
        self.assertFalse(set(records[0]) & FORBIDDEN_MODEL_COLUMNS)
        self.assertEqual(set(FEATURES), set(NUMERIC_FEATURES) | set(CATEGORICAL_FEATURES))

    def test_deterministic_ranking(self):
        rows = [row for row in synthetic_dataset() if row["split"] == "VALIDATION"]
        first = [row["candidate_id"] for row in daily_top_k(rows, "source_model_probability", 5)]
        second = [row["candidate_id"] for row in daily_top_k(list(reversed(rows)), "source_model_probability", 5)]
        self.assertEqual(first, second)

    def test_archive_holdout_never_participates_in_fit(self):
        rows = synthetic_dataset()
        models = fit_meta_models(rows)
        for model in models.values():
            self.assertEqual(model.m17_fit_splits_, ("TRAIN",))
            self.assertEqual(model.m17_archive_holdout_fit_rows_, 0)
            self.assertEqual(model.m17_fit_rows_, sum(row["split"] == "TRAIN" for row in rows))

    def test_report_generation_is_reproducible(self):
        rows = synthetic_dataset()
        models = fit_meta_models(rows)
        score_meta_models(rows, models)
        report_a = build_report(rows, {"source": "synthetic"}, models)
        report_b = build_report(rows, {"source": "synthetic"}, models)
        self.assertEqual(report_a, report_b)
        self.assertEqual(render_report(report_a), render_report(report_b))


if __name__ == "__main__":
    unittest.main()
