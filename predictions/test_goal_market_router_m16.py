import math

from django.test import SimpleTestCase

from predictions.services.model_arena.goal_market_router_m16 import (
    M13U_SOURCE_EXPERIMENT,
    M14_SOURCE_EXPERIMENT,
    CandidateValidationError,
    adapt_m13u_candidate,
    adapt_m14_25_candidate,
    candidate_edge,
    candidate_rank_key,
    route_match,
    validate_candidate,
)


class GoalMarketRouterM16Tests(SimpleTestCase):
    kickoff = "2026-09-26T18:00:00+00:00"

    def candidate(
        self,
        *,
        match_id=100,
        market="TOTALS_25",
        outcome="OVER",
        probability=0.60,
        market_probability=0.55,
        odds=1.80,
        source_experiment="source_a",
        source_freeze_sha256="sha-a",
    ):
        return {
            "match_id": match_id,
            "kickoff": self.kickoff,
            "market": market,
            "outcome": outcome,
            "probability": probability,
            "market_probability": (
                market_probability
            ),
            "odds": odds,
            "predicted_ev": (
                probability * odds - 1.0
            ),
            "source_experiment": (
                source_experiment
            ),
            "source_freeze_sha256": (
                source_freeze_sha256
            ),
        }

    def test_higher_ev_wins(self):
        low = self.candidate(
            probability=0.60,
            odds=1.70,
        )
        high = self.candidate(
            market="BTTS",
            outcome="YES",
            probability=0.60,
            odds=1.90,
            source_experiment="source_b",
        )

        selected = route_match(
            [low, high]
        )

        self.assertEqual(
            selected["market"],
            "BTTS",
        )

    def test_probability_breaks_equal_ev_tie(self):
        first = self.candidate(
            probability=0.60,
            odds=1.80,
        )

        second_probability = 0.675
        second_odds = 1.08 / second_probability

        second = self.candidate(
            market="BTTS",
            outcome="YES",
            probability=second_probability,
            odds=second_odds,
            source_experiment="source_b",
        )

        selected = route_match(
            [first, second],
            min_odds=1.10,
        )

        self.assertEqual(
            selected["market"],
            "BTTS",
        )

    def test_edge_breaks_equal_ev_probability_tie(self):
        weaker_edge = self.candidate(
            market_probability=0.58,
        )
        stronger_edge = self.candidate(
            market="BTTS",
            outcome="YES",
            market_probability=0.50,
            source_experiment="source_b",
        )

        selected = route_match(
            [weaker_edge, stronger_edge]
        )

        self.assertEqual(
            selected["market"],
            "BTTS",
        )

    def test_final_ordering_is_deterministic(self):
        totals = self.candidate(
            market="TOTALS_25",
            outcome="OVER",
            source_experiment="z_source",
        )
        btts = self.candidate(
            market="BTTS",
            outcome="YES",
            source_experiment="a_source",
        )

        selected = route_match(
            [totals, btts]
        )

        self.assertEqual(
            (selected["market"], selected["outcome"]),
            ("BTTS", "YES"),
        )

    def test_unsupported_market_rejected(self):
        row = self.candidate(
            market="TOTALS_15",
            outcome="OVER",
        )

        with self.assertRaises(
            CandidateValidationError
        ):
            validate_candidate(row)

    def test_nan_and_inf_rejected(self):
        row = self.candidate()
        row["probability"] = math.nan

        with self.assertRaises(
            CandidateValidationError
        ):
            validate_candidate(row)

        row = self.candidate()
        row["odds"] = math.inf

        with self.assertRaises(
            CandidateValidationError
        ):
            validate_candidate(row)

    def test_inconsistent_predicted_ev_rejected(self):
        row = self.candidate()
        row["predicted_ev"] = 0.999

        with self.assertRaises(
            CandidateValidationError
        ):
            validate_candidate(row)

    def test_default_min_odds_excludes_below_140(self):
        row = self.candidate(
            probability=0.80,
            odds=1.39,
        )

        self.assertIsNone(
            route_match([row])
        )

    def test_default_max_odds_is_exclusive_250(self):
        row = self.candidate(
            probability=0.50,
            odds=2.50,
        )

        self.assertIsNone(
            route_match([row])
        )

    def test_negative_ev_excluded_by_default(self):
        row = self.candidate(
            probability=0.50,
            odds=1.80,
        )

        self.assertLess(
            row["predicted_ev"],
            0.0,
        )
        self.assertIsNone(
            route_match([row])
        )

    def test_no_pick_returns_none(self):
        self.assertIsNone(
            route_match([])
        )

        row = self.candidate(
            probability=0.40,
            odds=1.80,
        )

        self.assertIsNone(
            route_match([row])
        )

    def test_multiple_match_ids_rejected(self):
        first = self.candidate(
            match_id=100,
        )
        second = self.candidate(
            match_id=101,
            market="BTTS",
            outcome="YES",
        )

        with self.assertRaises(ValueError):
            route_match(
                [first, second]
            )

    def test_m14_adapter(self):
        source = {
            "schema_version": 1,
            "experiment": (
                M14_SOURCE_EXPERIMENT
            ),
            "match_id": 200,
            "kickoff": self.kickoff,
            "line": 2.5,
            "outcome": "OVER",
            "median_odds": 1.80,
            "market_probability": 0.55,
            "m14_probability": 0.60,
            "m14_ev": 0.08,
            "freeze_sha256": "m14-sha",
            "candidate_created_at": (
                "2026-09-25T10:00:00+00:00"
            ),
            "snapshot_id": 999,
        }

        row = adapt_m14_25_candidate(
            source
        )

        self.assertEqual(
            row["market"],
            "TOTALS_25",
        )
        self.assertEqual(
            row["outcome"],
            "OVER",
        )
        self.assertEqual(
            row["probability"],
            0.60,
        )
        self.assertEqual(
            row["source_experiment"],
            M14_SOURCE_EXPERIMENT,
        )

    def test_m13u_adapter(self):
        source = {
            "match_id": 200,
            "kickoff": self.kickoff,
            "outcome": "YES",
            "median_odds": 1.80,
            "market_probability": 0.54,
            "m13u_probability": 0.60,
            "predicted_ev": 0.08,
            "m13_freeze_sha256": (
                "m13-sha"
            ),
            "candidate_created_at": (
                "2026-09-25T10:00:00+00:00"
            ),
            "snapshot_id": 1000,
        }

        row = adapt_m13u_candidate(
            source
        )

        self.assertEqual(
            row["market"],
            "BTTS",
        )
        self.assertEqual(
            row["outcome"],
            "YES",
        )
        self.assertEqual(
            row["source_experiment"],
            M13U_SOURCE_EXPERIMENT,
        )

    def test_source_freeze_sha_is_preserved(self):
        m14 = adapt_m14_25_candidate(
            {
                "experiment": (
                    M14_SOURCE_EXPERIMENT
                ),
                "match_id": 200,
                "kickoff": self.kickoff,
                "line": 2.5,
                "outcome": "UNDER",
                "median_odds": 1.60,
                "market_probability": 0.60,
                "m14_probability": 0.65,
                "m14_ev": 0.04,
                "freeze_sha256": (
                    "exact-m14-freeze"
                ),
            }
        )

        m13 = adapt_m13u_candidate(
            {
                "match_id": 200,
                "kickoff": self.kickoff,
                "outcome": "NO",
                "median_odds": 1.60,
                "market_probability": 0.60,
                "m13u_probability": 0.65,
                "predicted_ev": 0.04,
                "m13_freeze_sha256": (
                    "exact-m13-freeze"
                ),
            }
        )

        self.assertEqual(
            m14["source_freeze_sha256"],
            "exact-m14-freeze",
        )
        self.assertEqual(
            m13["source_freeze_sha256"],
            "exact-m13-freeze",
        )

    def test_input_order_does_not_change_result(self):
        first = self.candidate(
            market="TOTALS_25",
            outcome="OVER",
            probability=0.60,
            odds=1.80,
        )
        second = self.candidate(
            market="BTTS",
            outcome="YES",
            probability=0.65,
            odds=1.80,
            source_experiment="source_b",
        )

        a = route_match(
            [first, second]
        )
        b = route_match(
            [second, first]
        )

        self.assertEqual(
            a,
            b,
        )

    def test_m14_and_m13_compete_directly(self):
        m14 = adapt_m14_25_candidate(
            {
                "experiment": (
                    M14_SOURCE_EXPERIMENT
                ),
                "match_id": 300,
                "kickoff": self.kickoff,
                "line": 2.5,
                "outcome": "OVER",
                "median_odds": 1.80,
                "market_probability": 0.55,
                "m14_probability": 0.60,
                "m14_ev": 0.08,
                "freeze_sha256": "m14-sha",
            }
        )

        m13_probability = 0.62

        m13 = adapt_m13u_candidate(
            {
                "match_id": 300,
                "kickoff": self.kickoff,
                "outcome": "YES",
                "median_odds": 1.80,
                "market_probability": 0.54,
                "m13u_probability": (
                    m13_probability
                ),
                "predicted_ev": (
                    m13_probability
                    * 1.80
                    - 1.0
                ),
                "m13_freeze_sha256": (
                    "m13-sha"
                ),
            }
        )

        selected = route_match(
            [m14, m13]
        )

        self.assertEqual(
            selected["market"],
            "BTTS",
        )
        self.assertEqual(
            selected["outcome"],
            "YES",
        )

    def test_candidate_edge(self):
        row = self.candidate(
            probability=0.63,
            market_probability=0.55,
        )

        self.assertAlmostEqual(
            candidate_edge(row),
            0.08,
        )

    def test_rank_key_is_repeatable(self):
        row = self.candidate()

        self.assertEqual(
            candidate_rank_key(row),
            candidate_rank_key(
                dict(row)
            ),
        )
