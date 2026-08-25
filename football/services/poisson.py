import math

from django.db.models import Avg, Q

from football.models import Match


class PoissonPredictor:
    """
    Leakage-safe pre-match Poisson model.

    Uses only matches strictly before the target match.
    """

    MAX_GOALS = 8

    def __init__(
        self,
        tournament_id: int,
        history_window: int = 20,
        shrinkage: float = 5.0,
        decay: float = 0.95,
    ):
        self.tournament_id = tournament_id
        self.history_window = history_window
        self.shrinkage = shrinkage
        self.decay = decay

    # =====================================================
    # PUBLIC
    # =====================================================
    def _weighted_average(
        self,
        values,
        fallback,
    ):
        if not values:
            return fallback

        # values идут от старого к новому.
        count = len(values)

        weights = [
            self.decay ** (
                count - 1 - index
            )
            for index in range(count)
        ]

        weighted_sum = sum(
            value * weight
            for value, weight
            in zip(values, weights)
        )

        total_weight = sum(weights)

        if total_weight == 0:
            return fallback

        return (
            weighted_sum
            / total_weight
        )


    def predict(self, match):

        history = self._league_history(
            before=match.start_timestamp
        )

        if not history:
            return None

        league_home_avg = (
            sum(m.home_score for m in history)
            / len(history)
        )

        league_away_avg = (
            sum(m.away_score for m in history)
            / len(history)
        )

        home_matches = [
            m
            for m in reversed(history)
            if m.home_team_id
            == match.home_team_id
        ][:self.history_window]

        away_matches = [
            m
            for m in reversed(history)
            if m.away_team_id
            == match.away_team_id
        ][:self.history_window]

        home_matches.reverse()
        away_matches.reverse()

        # -----------------------------------------
        # HOME team
        # -----------------------------------------

        home_gf = self._weighted_average(
            [m.home_score for m in home_matches],
            fallback=league_home_avg,
        )

        home_ga = self._weighted_average(
            [m.away_score for m in home_matches],
            fallback=league_away_avg,
        )

        away_gf = self._weighted_average(
            [m.away_score for m in away_matches],
            fallback=league_away_avg,
        )

        away_ga = self._weighted_average(
            [m.home_score for m in away_matches],
            fallback=league_home_avg,
        )

        # -----------------------------------------
        # Raw attack / defence strength
        # -----------------------------------------

        home_attack = self._safe_ratio(
            home_gf,
            league_home_avg,
        )

        home_defence = self._safe_ratio(
            home_ga,
            league_away_avg,
        )

        away_attack = self._safe_ratio(
            away_gf,
            league_away_avg,
        )

        away_defence = self._safe_ratio(
            away_ga,
            league_home_avg,
        )

        # -----------------------------------------
        # Shrink small samples towards league avg
        # -----------------------------------------

        home_attack = self._shrink(
            home_attack,
            len(home_matches),
        )

        home_defence = self._shrink(
            home_defence,
            len(home_matches),
        )

        away_attack = self._shrink(
            away_attack,
            len(away_matches),
        )

        away_defence = self._shrink(
            away_defence,
            len(away_matches),
        )

        # -----------------------------------------
        # Expected goals
        # -----------------------------------------

        lambda_home = (
            league_home_avg
            * home_attack
            * away_defence
        )

        lambda_away = (
            league_away_avg
            * away_attack
            * home_defence
        )

        matrix = self._score_matrix(
            lambda_home,
            lambda_away,
        )

        probabilities = self._markets(
            matrix
        )

        return {
            "lambda_home": lambda_home,
            "lambda_away": lambda_away,

            "home_matches": len(
                home_matches
            ),
            "away_matches": len(
                away_matches
            ),

            **probabilities,
        }

    # =====================================================
    # HISTORY
    # =====================================================

    def _league_history(
        self,
        before,
    ):
        return list(
            Match.objects
            .filter(
                tournament__sofascore_id=(
                    self.tournament_id
                ),
                status="finished",
                start_timestamp__lt=before,
                home_score__isnull=False,
                away_score__isnull=False,
            )
            .select_related(
                "home_team",
                "away_team",
            )
            .order_by(
                "start_timestamp"
            )
        )

    # =====================================================
    # POISSON
    # =====================================================

    @staticmethod
    def _poisson(
        goals,
        expected,
    ):
        return (
            math.exp(-expected)
            * expected ** goals
            / math.factorial(goals)
        )

    def _score_matrix(
        self,
        lambda_home,
        lambda_away,
    ):
        matrix = []

        for home_goals in range(
            self.MAX_GOALS + 1
        ):
            for away_goals in range(
                self.MAX_GOALS + 1
            ):
                probability = (
                    self._poisson(
                        home_goals,
                        lambda_home,
                    )
                    * self._poisson(
                        away_goals,
                        lambda_away,
                    )
                )

                matrix.append((
                    home_goals,
                    away_goals,
                    probability,
                ))

        # Renormalize tiny omitted tail > MAX_GOALS.
        total = sum(
            item[2]
            for item in matrix
        )

        return [
            (
                hg,
                ag,
                probability / total,
            )
            for hg, ag, probability
            in matrix
        ]

    # =====================================================
    # MARKETS
    # =====================================================

    @staticmethod
    def _markets(matrix):

        home_win = 0.0
        draw = 0.0
        away_win = 0.0

        over_1_5 = 0.0
        over_2_5 = 0.0
        over_3_5 = 0.0

        btts = 0.0

        home_over_0_5 = 0.0
        home_over_1_5 = 0.0

        away_over_0_5 = 0.0
        away_over_1_5 = 0.0

        for hg, ag, probability in matrix:

            if hg > ag:
                home_win += probability

            elif hg == ag:
                draw += probability

            else:
                away_win += probability

            total = hg + ag

            if total > 1.5:
                over_1_5 += probability

            if total > 2.5:
                over_2_5 += probability

            if total > 3.5:
                over_3_5 += probability

            if hg > 0 and ag > 0:
                btts += probability

            if hg > 0:
                home_over_0_5 += probability

            if hg > 1:
                home_over_1_5 += probability

            if ag > 0:
                away_over_0_5 += probability

            if ag > 1:
                away_over_1_5 += probability

        return {
            "p_home": home_win,
            "p_draw": draw,
            "p_away": away_win,

            "p_over_1_5": over_1_5,
            "p_over_2_5": over_2_5,
            "p_over_3_5": over_3_5,

            "p_btts": btts,

            "p_home_over_0_5":
                home_over_0_5,

            "p_home_over_1_5":
                home_over_1_5,

            "p_away_over_0_5":
                away_over_0_5,

            "p_away_over_1_5":
                away_over_1_5,
        }

    # =====================================================
    # HELPERS
    # =====================================================

    @staticmethod
    def _average(
        values,
        fallback,
    ):
        if not values:
            return fallback

        return (
            sum(values)
            / len(values)
        )

    @staticmethod
    def _safe_ratio(
        value,
        denominator,
    ):
        if denominator == 0:
            return 1.0

        return value / denominator

    def _shrink(
        self,
        value,
        sample_size,
    ):
        return (
            sample_size * value
            + self.shrinkage
        ) / (
            sample_size
            + self.shrinkage
        )
