from datetime import datetime

from django.db.models import Prefetch, Q

from football.models import (
    Match,
    MatchStatistics,
    Team,
    ExternalProvider,
)


class XgFeatureBuilder:
    """
    Leakage-safe API-Football normalized-statistics features.

    Important:
    - historical matches are selected from Match first;
    - statistics availability NEVER changes the historical window;
    - only matches strictly before `before` are used;
    - missing statistics reduce coverage instead of pulling
      an older match into the window.
    """

    WINDOWS = (
        5,
        10,
        20,
    )

    def __init__(
        self,
        team: Team,
        before: datetime,
        provider=ExternalProvider.API_FOOTBALL,
    ):
        self.team = team
        self.before = before
        self.provider = provider

    # =========================================================
    # PUBLIC
    # =========================================================

    def build(self):

        return {
            "team_id":
                self.team.id,

            "team_name":
                self.team.name,

            "before":
                self.before,

            "provider":
                self.provider,

            "overall":
                self._build_scope(
                    mode="overall"
                ),

            "home":
                self._build_scope(
                    mode="home"
                ),

            "away":
                self._build_scope(
                    mode="away"
                ),
        }

    # =========================================================
    # SCOPES
    # =========================================================

    def _build_scope(
        self,
        mode,
    ):

        matches = self._get_matches(
            window=max(
                self.WINDOWS
            ),
            mode=mode,
        )

        result = {}

        for window in self.WINDOWS:

            window_matches = (
                matches[:window]
            )

            result[
                f"last_{window}"
            ] = self._build_window(
                window_matches
            )

        return result

    # =========================================================
    # MATCH QUERY
    # =========================================================

    def _get_matches(
        self,
        window,
        mode,
    ):

        base = (
            Match.objects
            .filter(
                start_timestamp__lt=(
                    self.before
                ),
                status="finished",
            )
            .exclude(
                tournament__name__icontains=(
                    "friendly"
                )
            )
        )

        if mode == "overall":

            queryset = base.filter(
                Q(
                    home_team=self.team
                )
                |
                Q(
                    away_team=self.team
                )
            )

        elif mode == "home":

            queryset = base.filter(
                home_team=self.team
            )

        elif mode == "away":

            queryset = base.filter(
                away_team=self.team
            )

        else:

            raise ValueError(
                f"Unknown mode: "
                f"{mode}"
            )

        statistics_prefetch = Prefetch(
            "normalized_statistics",
            queryset=(
                MatchStatistics.objects
                .filter(
                    provider=(
                        self.provider
                    )
                )
            ),
            to_attr=(
                "_xg_statistics"
            ),
        )

        return list(
            queryset
            .select_related(
                "home_team",
                "away_team",
                "tournament",
                "season",
            )
            .prefetch_related(
                statistics_prefetch
            )
            .order_by(
                "-start_timestamp"
            )[:window]
        )

    # =========================================================
    # WINDOW
    # =========================================================

    def _build_window(
        self,
        matches,
    ):

        rows = []

        for match in matches:

            statistics = (
                self._get_statistics(
                    match
                )
            )

            rows.append(
                self._match_row(
                    match,
                    statistics,
                )
            )

        available_rows = [
            row
            for row in rows
            if row[
                "has_statistics"
            ]
        ]

        expected = len(
            rows
        )

        available = len(
            available_rows
        )

        return {
            "matches":
                expected,

            "statistics_matches":
                available,

            "coverage":
                (
                    available
                    / expected
                    if expected
                    else None
                ),

            "xg":
                self._xg_features(
                    available_rows
                ),

            "shots":
                self._shot_features(
                    available_rows
                ),

            "possession":
                self._possession_features(
                    available_rows
                ),

            "passing":
                self._passing_features(
                    available_rows
                ),

            "corners":
                self._average_pair(
                    available_rows,
                    "corners_for",
                    "corners_against",
                ),

            "finishing":
                self._finishing_features(
                    available_rows
                ),
        }

    # =========================================================
    # MATCH -> TEAM PERSPECTIVE
    # =========================================================

    def _match_row(
        self,
        match,
        statistics,
    ):

        is_home = (
            match.home_team_id
            == self.team.id
        )

        if is_home:

            goals_for = (
                match.home_score
            )

            goals_against = (
                match.away_score
            )

        else:

            goals_for = (
                match.away_score
            )

            goals_against = (
                match.home_score
            )

        if statistics is None:

            return {
                "match_id":
                    match.id,

                "start_timestamp":
                    match.start_timestamp,

                "has_statistics":
                    False,

                "goals_for":
                    goals_for,

                "goals_against":
                    goals_against,
            }

        if is_home:

            values = {
                "xg_for":
                    statistics.home_xg,

                "xg_against":
                    statistics.away_xg,

                "shots_for":
                    statistics.home_shots,

                "shots_against":
                    statistics.away_shots,

                "shots_on_goal_for":
                    statistics.home_shots_on_goal,

                "shots_on_goal_against":
                    statistics.away_shots_on_goal,

                "shots_inside_box_for":
                    statistics.home_shots_inside_box,

                "shots_inside_box_against":
                    statistics.away_shots_inside_box,

                "possession_for":
                    statistics.home_possession,

                "possession_against":
                    statistics.away_possession,

                "corners_for":
                    statistics.home_corners,

                "corners_against":
                    statistics.away_corners,

                "passes_for":
                    statistics.home_passes,

                "passes_against":
                    statistics.away_passes,

                "passes_accurate_for":
                    statistics.home_passes_accurate,

                "passes_accurate_against":
                    statistics.away_passes_accurate,
            }

        else:

            values = {
                "xg_for":
                    statistics.away_xg,

                "xg_against":
                    statistics.home_xg,

                "shots_for":
                    statistics.away_shots,

                "shots_against":
                    statistics.home_shots,

                "shots_on_goal_for":
                    statistics.away_shots_on_goal,

                "shots_on_goal_against":
                    statistics.home_shots_on_goal,

                "shots_inside_box_for":
                    statistics.away_shots_inside_box,

                "shots_inside_box_against":
                    statistics.home_shots_inside_box,

                "possession_for":
                    statistics.away_possession,

                "possession_against":
                    statistics.home_possession,

                "corners_for":
                    statistics.away_corners,

                "corners_against":
                    statistics.home_corners,

                "passes_for":
                    statistics.away_passes,

                "passes_against":
                    statistics.home_passes,

                "passes_accurate_for":
                    statistics.away_passes_accurate,

                "passes_accurate_against":
                    statistics.home_passes_accurate,
            }

        return {
            "match_id":
                match.id,

            "start_timestamp":
                match.start_timestamp,

            "has_statistics":
                True,

            "goals_for":
                goals_for,

            "goals_against":
                goals_against,

            **values,
        }

    # =========================================================
    # xG
    # =========================================================

    def _xg_features(
        self,
        rows,
    ):

        xg_for = self._avg(
            rows,
            "xg_for",
        )

        xg_against = self._avg(
            rows,
            "xg_against",
        )

        return {
            "for_avg":
                xg_for,

            "against_avg":
                xg_against,

            "difference_avg":
                self._difference(
                    xg_for,
                    xg_against,
                ),
        }

    # =========================================================
    # SHOTS
    # =========================================================

    def _shot_features(
        self,
        rows,
    ):

        result = {}

        pairs = {
            "shots":
                (
                    "shots_for",
                    "shots_against",
                ),

            "shots_on_goal":
                (
                    "shots_on_goal_for",
                    "shots_on_goal_against",
                ),

            "shots_inside_box":
                (
                    "shots_inside_box_for",
                    "shots_inside_box_against",
                ),
        }

        for output, (
            field_for,
            field_against,
        ) in pairs.items():

            result[output] = (
                self._average_pair(
                    rows,
                    field_for,
                    field_against,
                )
            )

        shots = (
            self._avg(
                rows,
                "shots_for",
            )
        )

        shots_on_goal = (
            self._avg(
                rows,
                "shots_on_goal_for",
            )
        )

        xg_for = (
            self._avg(
                rows,
                "xg_for",
            )
        )

        result[
            "shot_accuracy"
        ] = self._ratio(
            shots_on_goal,
            shots,
        )

        result[
            "xg_per_shot"
        ] = self._ratio(
            xg_for,
            shots,
        )

        return result

    # =========================================================
    # POSSESSION
    # =========================================================

    def _possession_features(
        self,
        rows,
    ):

        return self._average_pair(
            rows,
            "possession_for",
            "possession_against",
        )

    # =========================================================
    # PASSING
    # =========================================================

    def _passing_features(
        self,
        rows,
    ):

        passes_for = (
            self._avg(
                rows,
                "passes_for",
            )
        )

        accurate_for = (
            self._avg(
                rows,
                "passes_accurate_for",
            )
        )

        passes_against = (
            self._avg(
                rows,
                "passes_against",
            )
        )

        accurate_against = (
            self._avg(
                rows,
                "passes_accurate_against",
            )
        )

        return {
            "passes_for_avg":
                passes_for,

            "passes_against_avg":
                passes_against,

            "accuracy_for":
                self._ratio(
                    accurate_for,
                    passes_for,
                ),

            "accuracy_against":
                self._ratio(
                    accurate_against,
                    passes_against,
                ),
        }

    # =========================================================
    # FINISHING / REGRESSION SIGNALS
    # =========================================================

    def _finishing_features(
        self,
        rows,
    ):

        goals_for = (
            self._avg(
                rows,
                "goals_for",
            )
        )

        goals_against = (
            self._avg(
                rows,
                "goals_against",
            )
        )

        xg_for = (
            self._avg(
                rows,
                "xg_for",
            )
        )

        xg_against = (
            self._avg(
                rows,
                "xg_against",
            )
        )

        return {
            "goals_for_avg":
                goals_for,

            "goals_against_avg":
                goals_against,

            # Positive:
            # scoring more than xG.
            "goals_minus_xg":
                self._difference(
                    goals_for,
                    xg_for,
                ),

            # Positive:
            # conceding more than xGA.
            "goals_against_minus_xga":
                self._difference(
                    goals_against,
                    xg_against,
                ),
        }

    # =========================================================
    # STATISTICS LOOKUP
    # =========================================================

    def _get_statistics(
        self,
        match,
    ):

        prefetched = getattr(
            match,
            "_xg_statistics",
            None,
        )

        if prefetched is not None:

            if not prefetched:
                return None

            return prefetched[0]

        return (
            MatchStatistics.objects
            .filter(
                match=match,
                provider=(
                    self.provider
                ),
            )
            .first()
        )

    # =========================================================
    # HELPERS
    # =========================================================

    @staticmethod
    def _avg(
        rows,
        key,
    ):

        values = [
            row[key]
            for row in rows
            if (
                row.get(key)
                is not None
            )
        ]

        if not values:
            return None

        return (
            sum(values)
            / len(values)
        )

    @classmethod
    def _average_pair(
        cls,
        rows,
        field_for,
        field_against,
    ):

        value_for = (
            cls._avg(
                rows,
                field_for,
            )
        )

        value_against = (
            cls._avg(
                rows,
                field_against,
            )
        )

        return {
            "for_avg":
                value_for,

            "against_avg":
                value_against,

            "difference_avg":
                cls._difference(
                    value_for,
                    value_against,
                ),
        }

    @staticmethod
    def _difference(
        left,
        right,
    ):

        if (
            left is None
            or
            right is None
        ):
            return None

        return (
            left - right
        )

    @staticmethod
    def _ratio(
        numerator,
        denominator,
    ):

        if (
            numerator is None
            or
            denominator is None
            or denominator == 0
        ):
            return None

        return (
            numerator
            / denominator
        )
