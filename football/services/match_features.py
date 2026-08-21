from football.models import Match
from football.services.features import TeamFeatureBuilder


class MatchFeatureBuilder:
    """
    Builds pre-match features for both teams.

    IMPORTANT:
    Only matches strictly before the target match
    are used by TeamFeatureBuilder.
    """

    WINDOWS = ("last_5", "last_10", "last_20")

    def __init__(self, match: Match):
        self.match = match
        self.before = match.start_timestamp

    # ======================================================
    # PUBLIC
    # ======================================================

    def build(self):
        home_features = self._build_team(
            self.match.home_team
        )

        away_features = self._build_team(
            self.match.away_team
        )

        return {
            "match_id": self.match.id,
            "sofascore_id": self.match.sofascore_id,

            "home_team": self.match.home_team.name,
            "away_team": self.match.away_team.name,

            "home": home_features,
            "away": away_features,

            "difference": self._build_differences(
                home_features,
                away_features,
            ),
        }

    # ======================================================
    # TEAM
    # ======================================================

    def _build_team(self, team):
        builder = TeamFeatureBuilder(
            team=team,
            before=self.before,
        )

        raw = builder.build()

        return {
            "team_id": raw["team_id"],
            "team_name": raw["team_name"],

            "overall": {
                window: self._flatten_window(
                    raw["overall"][window]
                )
                for window in self.WINDOWS
            },

            "home": {
                window: self._flatten_window(
                    raw["home"][window]
                )
                for window in self.WINDOWS
            },

            "away": {
                window: self._flatten_window(
                    raw["away"][window]
                )
                for window in self.WINDOWS
            },
        }

    # ======================================================
    # FLATTEN WINDOW
    # ======================================================

    @staticmethod
    def _flatten_window(data):
        """
        Converts TeamFeatureBuilder window into a
        convenient structure for MatchFeatureBuilder.

        Example:

            statistics.expected_goals.avg
                ->
            xg

            statistics.ball_possession.avg
                ->
            possession
        """

        statistics = data.get(
            "statistics",
            {},
        )

        derived = data.get(
            "derived",
            {},
        )

        result = {
            # Keep original sections.
            "matches": data.get("matches", 0),

            "form": data.get(
                "form",
                {},
            ),

            "goals": data.get(
                "goals",
                {},
            ),

            "statistics": statistics,

            "derived": derived,

            # Convenient scalar aliases.
            "xg": MatchFeatureBuilder._stat_avg(
                statistics,
                "expected_goals",
            ),

            "total_shots": MatchFeatureBuilder._stat_avg(
                statistics,
                "total_shots",
            ),

            "shots_on_target":
                MatchFeatureBuilder._stat_avg(
                    statistics,
                    "shots_on_target",
                ),

            "shots_inside_box":
                MatchFeatureBuilder._stat_avg(
                    statistics,
                    "shots_inside_box",
                ),

            "shots_outside_box":
                MatchFeatureBuilder._stat_avg(
                    statistics,
                    "shots_outside_box",
                ),

            "big_chances":
                MatchFeatureBuilder._stat_avg(
                    statistics,
                    "big_chances",
                ),

            "big_chances_scored":
                MatchFeatureBuilder._stat_avg(
                    statistics,
                    "big_chances_scored",
                ),

            "big_chances_missed":
                MatchFeatureBuilder._stat_avg(
                    statistics,
                    "big_chances_missed",
                ),

            "touches_penalty_area":
                MatchFeatureBuilder._stat_avg(
                    statistics,
                    "touches_penalty_area",
                ),

            "final_third_entries":
                MatchFeatureBuilder._stat_avg(
                    statistics,
                    "final_third_entries",
                ),

            "through_balls":
                MatchFeatureBuilder._stat_avg(
                    statistics,
                    "through_balls",
                ),

            "corners":
                MatchFeatureBuilder._stat_avg(
                    statistics,
                    "corners",
                ),

            "possession":
                MatchFeatureBuilder._stat_avg(
                    statistics,
                    "possession",
                ),

            "accurate_passes":
                MatchFeatureBuilder._stat_avg(
                    statistics,
                    "accurate_passes",
                ),

            "passes":
                MatchFeatureBuilder._stat_avg(
                    statistics,
                    "passes",
                ),

            "recoveries":
                MatchFeatureBuilder._stat_avg(
                    statistics,
                    "recoveries",
                ),

            "interceptions":
                MatchFeatureBuilder._stat_avg(
                    statistics,
                    "interceptions",
                ),

            "total_tackles":
                MatchFeatureBuilder._stat_avg(
                    statistics,
                    "total_tackles",
                ),

            "clearances":
                MatchFeatureBuilder._stat_avg(
                    statistics,
                    "clearances",
                ),

            "fouls":
                MatchFeatureBuilder._stat_avg(
                    statistics,
                    "fouls",
                ),

            "yellow_cards":
                MatchFeatureBuilder._stat_avg(
                    statistics,
                    "yellow_cards",
                ),

            "offsides":
                MatchFeatureBuilder._stat_avg(
                    statistics,
                    "offsides",
                ),

            # Derived features.
            "shot_accuracy":
                derived.get("shot_accuracy"),

            "xg_per_shot":
                derived.get("xg_per_shot"),

            "goals_per_shot":
                derived.get("goals_per_shot"),

            "goals_per_shot_on_target":
                derived.get(
                    "goals_per_shot_on_target"
                ),

            "big_chance_conversion":
                derived.get(
                    "big_chance_conversion"
                ),

            "pass_accuracy":
                derived.get("pass_accuracy"),

            "interceptions_per_match":
                derived.get(
                    "interceptions_per_match"
                ),

            "tackles_per_match":
                derived.get(
                    "tackles_per_match"
                ),

            "clearances_per_match":
                derived.get(
                    "clearances_per_match"
                ),

            "recoveries_per_match":
                derived.get(
                    "recoveries_per_match"
                ),
        }

        return result

    # ======================================================
    # STATISTIC HELPER
    # ======================================================

    @staticmethod
    def _stat_avg(statistics, key):
        value = statistics.get(key)

        if not isinstance(value, dict):
            return None

        return value.get("avg")

    # ======================================================
    # DIFFERENCES
    # ======================================================

    def _build_differences(
        self,
        home,
        away,
    ):
        result = {
            "overall": {},
            "home": {},
            "away": {},
        }

        for window in self.WINDOWS:

            result["overall"][window] = (
                self._difference_window(
                    home["overall"][window],
                    away["overall"][window],
                )
            )

            result["home"][window] = (
                self._difference_window(
                    home["home"][window],
                    away["home"][window],
                )
            )

            result["away"][window] = (
                self._difference_window(
                    home["away"][window],
                    away["away"][window],
                )
            )

        return result

    # ======================================================
    # WINDOW DIFFERENCE
    # ======================================================

    @staticmethod
    def _difference_window(
        home,
        away,
    ):
        """
        Calculate HOME - AWAY for all numerical
        scalar features.

        Nested dictionaries such as form/goals/statistics
        are also processed recursively.
        """

        result = {}

        for key, home_value in home.items():

            away_value = away.get(key)

            # ------------------------------------------------
            # Numeric scalar
            # ------------------------------------------------

            if (
                isinstance(home_value, (int, float))
                and not isinstance(home_value, bool)
                and isinstance(away_value, (int, float))
                and not isinstance(away_value, bool)
            ):
                result[key] = (
                    home_value - away_value
                )

            # ------------------------------------------------
            # Nested dictionary
            # ------------------------------------------------

            elif (
                isinstance(home_value, dict)
                and isinstance(away_value, dict)
            ):
                nested = (
                    MatchFeatureBuilder
                    ._difference_window(
                        home_value,
                        away_value,
                    )
                )

                if nested:
                    result[key] = nested

        return result