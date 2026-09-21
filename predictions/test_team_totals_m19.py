from math import log

from django.test import SimpleTestCase

from predictions.services.model_arena.team_totals_m19 import (
    LOSS,
    PUSH,
    WIN,
    evaluate_team_total,
    poisson_cdf,
    poisson_pmf,
    settle_team_total,
    team_total_expected_profit,
    team_total_fair_odds,
    team_total_state_probabilities,
)


class TeamTotalsM19Tests(
    SimpleTestCase
):
    def test_home_over_integer_win(self):
        result = settle_team_total(
            outcome="HOME_OVER",
            line=1.0,
            home_goals=2,
            away_goals=0,
            decimal_odds=1.90,
        )

        self.assertEqual(
            result.result,
            WIN,
        )
        self.assertAlmostEqual(
            result.profit_units,
            0.90,
        )

    def test_home_over_integer_push(self):
        result = settle_team_total(
            outcome="HOME_OVER",
            line=1.0,
            home_goals=1,
            away_goals=4,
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

    def test_home_over_integer_loss(self):
        result = settle_team_total(
            outcome="HOME_OVER",
            line=1.0,
            home_goals=0,
            away_goals=0,
            decimal_odds=1.90,
        )

        self.assertEqual(
            result.result,
            LOSS,
        )
        self.assertEqual(
            result.profit_units,
            -1.0,
        )

    def test_home_under_integer(self):
        win = settle_team_total(
            outcome="HOME_UNDER",
            line=2.0,
            home_goals=1,
            away_goals=5,
            decimal_odds=2.00,
        )

        push = settle_team_total(
            outcome="HOME_UNDER",
            line=2.0,
            home_goals=2,
            away_goals=5,
            decimal_odds=2.00,
        )

        loss = settle_team_total(
            outcome="HOME_UNDER",
            line=2.0,
            home_goals=3,
            away_goals=0,
            decimal_odds=2.00,
        )

        self.assertEqual(
            win.result,
            WIN,
        )
        self.assertEqual(
            push.result,
            PUSH,
        )
        self.assertEqual(
            loss.result,
            LOSS,
        )

    def test_away_market_uses_away_goals(self):
        result = settle_team_total(
            outcome="AWAY_OVER",
            line=1.5,
            home_goals=9,
            away_goals=2,
            decimal_odds=1.80,
        )

        self.assertEqual(
            result.team,
            "AWAY",
        )
        self.assertEqual(
            result.team_goals,
            2,
        )
        self.assertEqual(
            result.result,
            WIN,
        )

    def test_half_line_never_pushes(self):
        for goals in range(6):
            result = settle_team_total(
                outcome="HOME_OVER",
                line=1.5,
                home_goals=goals,
                away_goals=0,
                decimal_odds=1.90,
            )

            self.assertNotEqual(
                result.result,
                PUSH,
            )

    def test_poisson_pmf_zero(self):
        self.assertAlmostEqual(
            poisson_pmf(
                1.0,
                0,
            ),
            0.36787944117144233,
        )

    def test_poisson_cdf_one(self):
        value = poisson_cdf(
            1.0,
            1,
        )

        self.assertAlmostEqual(
            value,
            2.0 / 2.718281828459045,
            places=12,
        )

    def test_half_line_probabilities_sum_to_one(self):
        probabilities = (
            team_total_state_probabilities(
                lambda_home=1.65,
                lambda_away=1.10,
                outcome="HOME_OVER",
                line=1.5,
            )
        )

        self.assertAlmostEqual(
            sum(
                probabilities.values()
            ),
            1.0,
            places=12,
        )

        self.assertEqual(
            probabilities[PUSH],
            0.0,
        )

    def test_integer_line_has_push_probability(self):
        probabilities = (
            team_total_state_probabilities(
                lambda_home=1.65,
                lambda_away=1.10,
                outcome="HOME_OVER",
                line=1.0,
            )
        )

        self.assertGreater(
            probabilities[PUSH],
            0.0,
        )

        self.assertAlmostEqual(
            sum(
                probabilities.values()
            ),
            1.0,
            places=12,
        )

    def test_over_under_are_complements_on_half_line(self):
        over = (
            team_total_state_probabilities(
                lambda_home=1.65,
                lambda_away=1.10,
                outcome="HOME_OVER",
                line=1.5,
            )
        )

        under = (
            team_total_state_probabilities(
                lambda_home=1.65,
                lambda_away=1.10,
                outcome="HOME_UNDER",
                line=1.5,
            )
        )

        self.assertAlmostEqual(
            over[WIN],
            under[LOSS],
            places=12,
        )

        self.assertAlmostEqual(
            over[LOSS],
            under[WIN],
            places=12,
        )

    def test_over_under_are_mirrors_on_integer_line(self):
        over = (
            team_total_state_probabilities(
                lambda_home=1.65,
                lambda_away=1.10,
                outcome="HOME_OVER",
                line=1.0,
            )
        )

        under = (
            team_total_state_probabilities(
                lambda_home=1.65,
                lambda_away=1.10,
                outcome="HOME_UNDER",
                line=1.0,
            )
        )

        self.assertAlmostEqual(
            over[WIN],
            under[LOSS],
            places=12,
        )

        self.assertAlmostEqual(
            over[PUSH],
            under[PUSH],
            places=12,
        )

        self.assertAlmostEqual(
            over[LOSS],
            under[WIN],
            places=12,
        )

    def test_lambda_log_two_over_half_is_fifty_percent(self):
        lam = log(
            2.0
        )

        probabilities = (
            team_total_state_probabilities(
                lambda_home=lam,
                lambda_away=1.0,
                outcome="HOME_OVER",
                line=0.5,
            )
        )

        self.assertAlmostEqual(
            probabilities[WIN],
            0.5,
            places=12,
        )

        self.assertAlmostEqual(
            team_total_fair_odds(
                probabilities
            ),
            2.0,
            places=12,
        )

    def test_fair_odds_give_zero_ev_on_integer_line(self):
        probabilities = (
            team_total_state_probabilities(
                lambda_home=1.55,
                lambda_away=1.20,
                outcome="HOME_OVER",
                line=1.0,
            )
        )

        fair = team_total_fair_odds(
            probabilities
        )

        ev = team_total_expected_profit(
            probabilities,
            fair,
        )

        self.assertAlmostEqual(
            ev,
            0.0,
            places=12,
        )

    def test_price_above_fair_positive_ev(self):
        probabilities = (
            team_total_state_probabilities(
                lambda_home=1.55,
                lambda_away=1.20,
                outcome="HOME_OVER",
                line=1.5,
            )
        )

        fair = team_total_fair_odds(
            probabilities
        )

        self.assertGreater(
            team_total_expected_profit(
                probabilities,
                fair + 0.20,
            ),
            0.0,
        )

    def test_price_below_fair_negative_ev(self):
        probabilities = (
            team_total_state_probabilities(
                lambda_home=1.55,
                lambda_away=1.20,
                outcome="HOME_OVER",
                line=1.5,
            )
        )

        fair = team_total_fair_odds(
            probabilities
        )

        price = max(
            1.01,
            fair - 0.20,
        )

        self.assertLess(
            team_total_expected_profit(
                probabilities,
                price,
            ),
            0.0,
        )

    def test_away_uses_away_lambda(self):
        first = evaluate_team_total(
            lambda_home=5.0,
            lambda_away=0.8,
            outcome="AWAY_OVER",
            line=0.5,
            decimal_odds=2.00,
        )

        second = evaluate_team_total(
            lambda_home=0.1,
            lambda_away=0.8,
            outcome="AWAY_OVER",
            line=0.5,
            decimal_odds=2.00,
        )

        self.assertAlmostEqual(
            first.p_win,
            second.p_win,
            places=12,
        )

        self.assertAlmostEqual(
            first.lambda_team,
            0.8,
        )

    def test_home_uses_home_lambda(self):
        first = evaluate_team_total(
            lambda_home=1.8,
            lambda_away=0.1,
            outcome="HOME_OVER",
            line=1.5,
            decimal_odds=1.90,
        )

        second = evaluate_team_total(
            lambda_home=1.8,
            lambda_away=5.0,
            outcome="HOME_OVER",
            line=1.5,
            decimal_odds=1.90,
        )

        self.assertAlmostEqual(
            first.p_win,
            second.p_win,
            places=12,
        )

        self.assertAlmostEqual(
            first.lambda_team,
            1.8,
        )

    def test_complete_evaluation(self):
        result = evaluate_team_total(
            lambda_home=1.65,
            lambda_away=1.10,
            outcome="HOME_OVER",
            line=1.5,
            decimal_odds=1.90,
        )

        self.assertEqual(
            result.team,
            "HOME",
        )

        self.assertEqual(
            result.side,
            "OVER",
        )

        self.assertAlmostEqual(
            sum(
                result.probabilities.values()
            ),
            1.0,
            places=12,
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

    def test_invalid_outcome_rejected(self):
        with self.assertRaises(
            ValueError
        ):
            evaluate_team_total(
                lambda_home=1.5,
                lambda_away=1.2,
                outcome="HOME_YES",
                line=1.5,
                decimal_odds=1.90,
            )

    def test_quarter_line_rejected(self):
        with self.assertRaises(
            ValueError
        ):
            evaluate_team_total(
                lambda_home=1.5,
                lambda_away=1.2,
                outcome="HOME_OVER",
                line=1.25,
                decimal_odds=1.90,
            )

    def test_negative_lambda_rejected(self):
        with self.assertRaises(
            ValueError
        ):
            evaluate_team_total(
                lambda_home=-0.1,
                lambda_away=1.2,
                outcome="HOME_OVER",
                line=1.5,
                decimal_odds=1.90,
            )
