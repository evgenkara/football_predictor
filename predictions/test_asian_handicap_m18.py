from django.test import SimpleTestCase

from predictions.services.model_arena.asian_handicap_m18 import (
    HALF_LOSS,
    HALF_WIN,
    LOSS,
    PUSH,
    WIN,
    effective_handicap,
    settle_asian_handicap,
    settlement_profit,
    split_handicap,
)


class AsianHandicapM18Tests(
    SimpleTestCase
):
    def test_api_football_home_axis_semantics(self):
        self.assertEqual(
            effective_handicap(
                "HOME",
                -1.25,
            ),
            -1.25,
        )

        self.assertEqual(
            effective_handicap(
                "AWAY",
                -1.25,
            ),
            1.25,
        )

        self.assertEqual(
            effective_handicap(
                "HOME",
                0.75,
            ),
            0.75,
        )

        self.assertEqual(
            effective_handicap(
                "AWAY",
                0.75,
            ),
            -0.75,
        )

    def test_quarter_line_splitting(self):
        self.assertEqual(
            split_handicap(-0.25),
            (-0.5, 0.0),
        )
        self.assertEqual(
            split_handicap(0.25),
            (0.0, 0.5),
        )
        self.assertEqual(
            split_handicap(-0.75),
            (-1.0, -0.5),
        )
        self.assertEqual(
            split_handicap(0.75),
            (0.5, 1.0),
        )

    def test_integer_and_half_lines_do_not_split(self):
        self.assertEqual(
            split_handicap(0.0),
            (0.0,),
        )
        self.assertEqual(
            split_handicap(-0.5),
            (-0.5,),
        )
        self.assertEqual(
            split_handicap(1.0),
            (1.0,),
        )

    def test_home_minus_quarter_draw_is_half_loss(self):
        result = settle_asian_handicap(
            side="HOME",
            provider_line=-0.25,
            home_goals=1,
            away_goals=1,
            decimal_odds=1.90,
        )

        self.assertEqual(
            result.effective_handicap,
            -0.25,
        )
        self.assertEqual(
            result.component_results,
            (LOSS, PUSH),
        )
        self.assertEqual(
            result.result,
            HALF_LOSS,
        )
        self.assertEqual(
            result.profit_units,
            -0.5,
        )

    def test_home_plus_quarter_draw_is_half_win(self):
        result = settle_asian_handicap(
            side="HOME",
            provider_line=0.25,
            home_goals=1,
            away_goals=1,
            decimal_odds=1.90,
        )

        self.assertEqual(
            result.component_results,
            (PUSH, WIN),
        )
        self.assertEqual(
            result.result,
            HALF_WIN,
        )
        self.assertAlmostEqual(
            result.profit_units,
            0.45,
        )

    def test_home_minus_three_quarters_win_by_one_is_half_win(self):
        result = settle_asian_handicap(
            side="HOME",
            provider_line=-0.75,
            home_goals=2,
            away_goals=1,
            decimal_odds=2.00,
        )

        self.assertEqual(
            result.component_handicaps,
            (-1.0, -0.5),
        )
        self.assertEqual(
            result.component_results,
            (PUSH, WIN),
        )
        self.assertEqual(
            result.result,
            HALF_WIN,
        )
        self.assertAlmostEqual(
            result.profit_units,
            0.5,
        )

    def test_home_plus_three_quarters_loss_by_one_is_half_loss(self):
        result = settle_asian_handicap(
            side="HOME",
            provider_line=0.75,
            home_goals=0,
            away_goals=1,
            decimal_odds=1.80,
        )

        self.assertEqual(
            result.component_results,
            (LOSS, PUSH),
        )
        self.assertEqual(
            result.result,
            HALF_LOSS,
        )
        self.assertEqual(
            result.profit_units,
            -0.5,
        )

    def test_integer_line_can_push(self):
        result = settle_asian_handicap(
            side="HOME",
            provider_line=-1.0,
            home_goals=2,
            away_goals=1,
            decimal_odds=1.90,
        )

        self.assertEqual(
            result.result,
            PUSH,
        )
        self.assertEqual(
            result.profit_units,
            0.0,
        )

    def test_half_line_has_no_push(self):
        win = settle_asian_handicap(
            side="HOME",
            provider_line=-0.5,
            home_goals=2,
            away_goals=1,
            decimal_odds=1.90,
        )

        loss = settle_asian_handicap(
            side="HOME",
            provider_line=-0.5,
            home_goals=1,
            away_goals=1,
            decimal_odds=1.90,
        )

        self.assertEqual(
            win.result,
            WIN,
        )
        self.assertEqual(
            loss.result,
            LOSS,
        )

    def test_away_side_inverts_provider_line(self):
        # API provider pair:
        # Home -0.25 / Away -0.25
        #
        # Selecting AWAY therefore means AWAY +0.25.
        result = settle_asian_handicap(
            side="AWAY",
            provider_line=-0.25,
            home_goals=1,
            away_goals=1,
            decimal_odds=1.90,
        )

        self.assertEqual(
            result.effective_handicap,
            0.25,
        )
        self.assertEqual(
            result.result,
            HALF_WIN,
        )

    def test_provider_plus_line_is_negative_for_away(self):
        # API provider pair:
        # Home +0.75 / Away +0.75
        #
        # AWAY selection is AWAY -0.75.
        result = settle_asian_handicap(
            side="AWAY",
            provider_line=0.75,
            home_goals=0,
            away_goals=1,
            decimal_odds=1.80,
        )

        self.assertEqual(
            result.effective_handicap,
            -0.75,
        )
        self.assertEqual(
            result.result,
            HALF_WIN,
        )

    def test_flat_stake_profit_states(self):
        self.assertAlmostEqual(
            settlement_profit(
                WIN,
                1.80,
            ),
            0.80,
        )
        self.assertAlmostEqual(
            settlement_profit(
                HALF_WIN,
                1.80,
            ),
            0.40,
        )
        self.assertEqual(
            settlement_profit(
                PUSH,
                1.80,
            ),
            0.0,
        )
        self.assertEqual(
            settlement_profit(
                HALF_LOSS,
                1.80,
            ),
            -0.5,
        )
        self.assertEqual(
            settlement_profit(
                LOSS,
                1.80,
            ),
            -1.0,
        )

    def test_invalid_non_quarter_line_rejected(self):
        with self.assertRaises(
            ValueError
        ):
            split_handicap(
                0.30
            )

    def test_invalid_side_rejected(self):
        with self.assertRaises(
            ValueError
        ):
            effective_handicap(
                "DRAW",
                0.0,
            )

    def test_invalid_odds_rejected(self):
        with self.assertRaises(
            ValueError
        ):
            settlement_profit(
                WIN,
                1.0,
            )


class AsianHandicapM18PoissonTests(
    SimpleTestCase
):
    def _api(self):
        from predictions.services.model_arena.asian_handicap_m18 import (
            asian_handicap_expected_profit,
            asian_handicap_fair_odds,
            asian_handicap_state_probabilities,
            evaluate_asian_handicap,
        )

        return (
            asian_handicap_expected_profit,
            asian_handicap_fair_odds,
            asian_handicap_state_probabilities,
            evaluate_asian_handicap,
        )

    def test_state_probabilities_sum_to_one(self):
        (
            _expected_profit,
            _fair_odds,
            probabilities,
            _evaluate,
        ) = self._api()

        result = probabilities(
            lambda_home=1.65,
            lambda_away=1.10,
            side="HOME",
            provider_line=-0.75,
        )

        self.assertAlmostEqual(
            sum(result.values()),
            1.0,
            places=10,
        )

        for value in result.values():
            self.assertGreaterEqual(
                value,
                0.0,
            )
            self.assertLessEqual(
                value,
                1.0,
            )

    def test_minus_half_has_only_win_or_loss(self):
        (
            _expected_profit,
            _fair_odds,
            probabilities,
            _evaluate,
        ) = self._api()

        result = probabilities(
            lambda_home=1.65,
            lambda_away=1.10,
            side="HOME",
            provider_line=-0.5,
        )

        self.assertAlmostEqual(
            result[HALF_WIN],
            0.0,
        )
        self.assertAlmostEqual(
            result[PUSH],
            0.0,
        )
        self.assertAlmostEqual(
            result[HALF_LOSS],
            0.0,
        )

        self.assertAlmostEqual(
            result[WIN]
            + result[LOSS],
            1.0,
            places=10,
        )

    def test_zero_line_has_win_push_loss_only(self):
        (
            _expected_profit,
            _fair_odds,
            probabilities,
            _evaluate,
        ) = self._api()

        result = probabilities(
            lambda_home=1.40,
            lambda_away=1.40,
            side="HOME",
            provider_line=0.0,
        )

        self.assertGreater(
            result[PUSH],
            0.0,
        )

        self.assertAlmostEqual(
            result[HALF_WIN],
            0.0,
        )
        self.assertAlmostEqual(
            result[HALF_LOSS],
            0.0,
        )

        self.assertAlmostEqual(
            result[WIN],
            result[LOSS],
            places=10,
        )

    def test_equal_lambdas_zero_handicap_fair_odds_is_two(self):
        (
            _expected_profit,
            fair_odds,
            probabilities,
            _evaluate,
        ) = self._api()

        result = probabilities(
            lambda_home=1.35,
            lambda_away=1.35,
            side="HOME",
            provider_line=0.0,
        )

        self.assertAlmostEqual(
            fair_odds(result),
            2.0,
            places=9,
        )

    def test_half_goal_fair_odds_matches_inverse_win_probability(self):
        (
            _expected_profit,
            fair_odds,
            probabilities,
            _evaluate,
        ) = self._api()

        result = probabilities(
            lambda_home=1.70,
            lambda_away=1.00,
            side="HOME",
            provider_line=-0.5,
        )

        self.assertAlmostEqual(
            fair_odds(result),
            1.0 / result[WIN],
            places=9,
        )

    def test_fair_odds_produce_zero_expected_profit(self):
        (
            expected_profit,
            fair_odds,
            probabilities,
            _evaluate,
        ) = self._api()

        result = probabilities(
            lambda_home=1.72,
            lambda_away=1.08,
            side="HOME",
            provider_line=-0.75,
        )

        price = fair_odds(
            result
        )

        self.assertAlmostEqual(
            expected_profit(
                result,
                price,
            ),
            0.0,
            places=9,
        )

    def test_price_above_fair_is_positive_ev(self):
        (
            expected_profit,
            fair_odds,
            probabilities,
            _evaluate,
        ) = self._api()

        result = probabilities(
            lambda_home=1.60,
            lambda_away=1.20,
            side="HOME",
            provider_line=-0.25,
        )

        fair = fair_odds(
            result
        )

        self.assertGreater(
            expected_profit(
                result,
                fair + 0.20,
            ),
            0.0,
        )

        self.assertLess(
            expected_profit(
                result,
                max(
                    1.01,
                    fair - 0.20,
                ),
            ),
            0.0,
        )

    def test_quarter_line_has_half_state_probability(self):
        (
            _expected_profit,
            _fair_odds,
            probabilities,
            _evaluate,
        ) = self._api()

        minus_quarter = probabilities(
            lambda_home=1.50,
            lambda_away=1.20,
            side="HOME",
            provider_line=-0.25,
        )

        plus_quarter = probabilities(
            lambda_home=1.50,
            lambda_away=1.20,
            side="HOME",
            provider_line=0.25,
        )

        self.assertGreater(
            minus_quarter[
                HALF_LOSS
            ],
            0.0,
        )

        self.assertGreater(
            plus_quarter[
                HALF_WIN
            ],
            0.0,
        )

    def test_away_provider_line_is_inverted_in_poisson_evaluation(self):
        (
            _expected_profit,
            _fair_odds,
            probabilities,
            _evaluate,
        ) = self._api()

        away = probabilities(
            lambda_home=1.65,
            lambda_away=1.10,
            side="AWAY",
            provider_line=-0.25,
        )

        # Away -0.25 in the API payload means effective Away +0.25.
        # The equivalent HOME-axis comparison after swapping lambdas is
        # HOME +0.25.
        mirrored = probabilities(
            lambda_home=1.10,
            lambda_away=1.65,
            side="HOME",
            provider_line=0.25,
        )

        for state in (
            WIN,
            HALF_WIN,
            PUSH,
            HALF_LOSS,
            LOSS,
        ):
            self.assertAlmostEqual(
                away[state],
                mirrored[state],
                places=10,
            )

    def test_evaluator_returns_complete_valuation(self):
        (
            _expected_profit,
            _fair_odds,
            _probabilities,
            evaluate,
        ) = self._api()

        result = evaluate(
            lambda_home=1.65,
            lambda_away=1.10,
            side="HOME",
            provider_line=-0.75,
            decimal_odds=1.90,
        )

        self.assertEqual(
            result.side,
            "HOME",
        )

        self.assertEqual(
            result.effective_handicap,
            -0.75,
        )

        self.assertAlmostEqual(
            sum(
                result.probabilities.values()
            ),
            1.0,
            places=10,
        )

        self.assertAlmostEqual(
            result.expected_return,
            1.0
            + result.expected_profit_units,
        )

        self.assertGreater(
            result.fair_odds,
            1.0,
        )

    def test_deterministic_evaluation(self):
        (
            _expected_profit,
            _fair_odds,
            _probabilities,
            evaluate,
        ) = self._api()

        kwargs = dict(
            lambda_home=1.83,
            lambda_away=0.94,
            side="HOME",
            provider_line=-0.75,
            decimal_odds=1.91,
        )

        first = evaluate(
            **kwargs
        )
        second = evaluate(
            **kwargs
        )

        self.assertEqual(
            first,
            second,
        )

    def test_invalid_lambda_rejected(self):
        (
            _expected_profit,
            _fair_odds,
            probabilities,
            _evaluate,
        ) = self._api()

        with self.assertRaises(
            ValueError
        ):
            probabilities(
                lambda_home=-0.1,
                lambda_away=1.0,
                side="HOME",
                provider_line=-0.5,
            )
