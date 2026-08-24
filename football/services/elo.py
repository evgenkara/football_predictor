class EloTracker:
    """
    Leakage-safe Elo ratings.

    Rating is read BEFORE a match and updated only
    AFTER the final score of that match is known.
    """

    def __init__(
        self,
        base_rating=1500.0,
        k_factor=20.0,
        home_advantage=80.0,
    ):
        self.base_rating = base_rating
        self.k_factor = k_factor
        self.home_advantage = home_advantage

        self.ratings = {}
        self.matches_played = {}

    def rating(self, team_id):
        return self.ratings.get(
            team_id,
            self.base_rating,
        )

    def match_count(self, team_id):
        return self.matches_played.get(
            team_id,
            0,
        )

    def expected_home(self, home_id, away_id):
        home_rating = self.rating(home_id)
        away_rating = self.rating(away_id)

        adjusted_home = (
            home_rating
            + self.home_advantage
        )

        return 1.0 / (
            1.0
            + 10.0 ** (
                (away_rating - adjusted_home)
                / 400.0
            )
        )

    def features(self, home_id, away_id):
        home_rating = self.rating(home_id)
        away_rating = self.rating(away_id)

        return {
            "elo_home": home_rating,
            "elo_away": away_rating,

            "elo_diff": (
                home_rating
                - away_rating
            ),

            "elo_expected_home": (
                self.expected_home(
                    home_id,
                    away_id,
                )
            ),

            "elo_home_matches": (
                self.match_count(home_id)
            ),

            "elo_away_matches": (
                self.match_count(away_id)
            ),
        }

    def update(self, match):
        if (
            match.home_score is None
            or match.away_score is None
        ):
            return

        home_id = match.home_team_id
        away_id = match.away_team_id

        home_rating = self.rating(
            home_id
        )

        away_rating = self.rating(
            away_id
        )

        expected_home = self.expected_home(
            home_id,
            away_id,
        )

        if match.home_score > match.away_score:
            actual_home = 1.0

        elif match.home_score == match.away_score:
            actual_home = 0.5

        else:
            actual_home = 0.0

        change = (
            self.k_factor
            * (
                actual_home
                - expected_home
            )
        )

        self.ratings[home_id] = (
            home_rating + change
        )

        self.ratings[away_id] = (
            away_rating - change
        )

        self.matches_played[home_id] = (
            self.match_count(home_id) + 1
        )

        self.matches_played[away_id] = (
            self.match_count(away_id) + 1
        )
