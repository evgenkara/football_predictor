import math


class OnlineStrengthPredictor:
    """
    Leakage-safe online attack/defence ratings.

    Ratings are stored in log-space.

    Prediction:
        lambda_home =
            league_home_avg
            * home_attack
            * away_defence

        lambda_away =
            league_away_avg
            * away_attack
            * home_defence

    After the match ratings are updated using
    the Poisson log-likelihood gradient.
    """

    MAX_GOALS = 8

    def __init__(
        self,
        learning_rate=0.05,
    ):
        self.learning_rate = learning_rate

        self.attack = {}
        self.defence = {}

        self.total_matches = 0
        self.total_home_goals = 0
        self.total_away_goals = 0

    # =====================================================
    # RATINGS
    # =====================================================

    def _attack_log(self, team_id):
        return self.attack.get(
            team_id,
            0.0,
        )

    def _defence_log(self, team_id):
        return self.defence.get(
            team_id,
            0.0,
        )

    def attack_strength(self, team_id):
        return math.exp(
            self._attack_log(team_id)
        )

    def defence_strength(self, team_id):
        return math.exp(
            self._defence_log(team_id)
        )

    # =====================================================
    # LEAGUE BASELINES
    # =====================================================

    @property
    def league_home_avg(self):

        if self.total_matches == 0:
            return 1.50

        return (
            self.total_home_goals
            / self.total_matches
        )

    @property
    def league_away_avg(self):

        if self.total_matches == 0:
            return 1.20

        return (
            self.total_away_goals
            / self.total_matches
        )

    # =====================================================
    # PREDICTION
    # =====================================================

    def expected_goals(
        self,
        home_team_id,
        away_team_id,
    ):

        lambda_home = (
            self.league_home_avg
            * self.attack_strength(
                home_team_id
            )
            * self.defence_strength(
                away_team_id
            )
        )

        lambda_away = (
            self.league_away_avg
            * self.attack_strength(
                away_team_id
            )
            * self.defence_strength(
                home_team_id
            )
        )

        return (
            lambda_home,
            lambda_away,
        )

    def predict(
        self,
        home_team_id,
        away_team_id,
    ):

        lambda_home, lambda_away = (
            self.expected_goals(
                home_team_id,
                away_team_id,
            )
        )

        matrix = self._score_matrix(
            lambda_home,
            lambda_away,
        )

        home = 0.0
        draw = 0.0
        away = 0.0

        for hg, ag, probability in matrix:

            if hg > ag:
                home += probability

            elif hg == ag:
                draw += probability

            else:
                away += probability

        return {
            "lambda_home": lambda_home,
            "lambda_away": lambda_away,

            "p_home": home,
            "p_draw": draw,
            "p_away": away,
        }

    # =====================================================
    # UPDATE
    # =====================================================

    def update(
        self,
        home_team_id,
        away_team_id,
        home_goals,
        away_goals,
    ):

        lambda_home, lambda_away = (
            self.expected_goals(
                home_team_id,
                away_team_id,
            )
        )

        # Poisson log-likelihood gradient.
        home_error = (
            home_goals
            - lambda_home
        )

        away_error = (
            away_goals
            - lambda_away
        )

        lr = self.learning_rate

        # Home scored more than expected:
        #   home attack ↑
        #   away defence becomes weaker ↑
        #
        # Defence strength > 1 means conceding
        # more goals than league average.

        self.attack[home_team_id] = (
            self._attack_log(
                home_team_id
            )
            + lr * home_error
        )

        self.defence[away_team_id] = (
            self._defence_log(
                away_team_id
            )
            + lr * home_error
        )

        self.attack[away_team_id] = (
            self._attack_log(
                away_team_id
            )
            + lr * away_error
        )

        self.defence[home_team_id] = (
            self._defence_log(
                home_team_id
            )
            + lr * away_error
        )

        self._clip_team(
            home_team_id
        )

        self._clip_team(
            away_team_id
        )

        # League averages are updated ONLY
        # after ratings/prediction for this match.

        self.total_matches += 1

        self.total_home_goals += (
            home_goals
        )

        self.total_away_goals += (
            away_goals
        )

    def _clip_team(
        self,
        team_id,
    ):
        """
        Protect against explosive ratings.
        Strength is constrained roughly to
        [0.4, 2.5].
        """

        minimum = math.log(0.4)
        maximum = math.log(2.5)

        self.attack[team_id] = min(
            maximum,
            max(
                minimum,
                self._attack_log(team_id),
            ),
        )

        self.defence[team_id] = min(
            maximum,
            max(
                minimum,
                self._defence_log(team_id),
            ),
        )

    # =====================================================
    # POISSON MATRIX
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

                matrix.append(
                    (
                        home_goals,
                        away_goals,
                        probability,
                    )
                )

        total = sum(
            probability
            for _, _, probability
            in matrix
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
