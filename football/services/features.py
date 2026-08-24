from datetime import datetime

from django.db.models import Prefetch, Q

from football.models import Match, RawMatchData, Team


class TeamFeatureBuilder:
    """
    Builds historical features for a team.

    All matches are strictly before `before`.

    Provides:
        overall -> all previous matches
        home    -> previous home matches
        away    -> previous away matches

    Windows:
        5, 10, 20
    """

    WINDOWS = (5, 10, 20)

    def __init__(
        self,
        team: Team,
        before: datetime,
    ):
        self.team = team
        self.before = before

    # =========================================================
    # PUBLIC
    # =========================================================

    def build(self):
        return {
            "team_id": self.team.id,
            "team_name": self.team.name,

            "overall": self._build_scope(
                mode="overall"
            ),

            "home": self._build_scope(
                mode="home"
            ),

            "away": self._build_scope(
                mode="away"
            ),
        }


    def _build_scope(self, mode):
        matches = self._get_matches(
            window=max(self.WINDOWS),
            mode=mode,
        )

        return {
            f"last_{window}": self._build_window(
                matches[:window]
            )
            for window in self.WINDOWS
        }

    # =========================================================
    # MATCH QUERY
    # =========================================================

    def _get_matches(self, window, mode):
        base = Match.objects.filter(
            start_timestamp__lt=self.before,
            status="finished",
        )

        if mode == "overall":
            queryset = base.filter(
                Q(home_team=self.team)
                | Q(away_team=self.team)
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
                f"Unknown mode: {mode}"
            )

        queryset = queryset.exclude(
            tournament__name__icontains="friendly"
        )

        statistics_prefetch = Prefetch(
            "raw_data_items",
            queryset=RawMatchData.objects.filter(
                data_type=RawMatchData.DataType.STATISTICS
            ),
            to_attr="_statistics_raw",
        )

        return list(
            queryset
            .select_related(
                "home_team",
                "away_team",
                "tournament",
            )
            .prefetch_related(
                statistics_prefetch
            )
            .order_by("-start_timestamp")[:window]
        )

    # =========================================================
    # WINDOW
    # =========================================================

    def _build_window(self, matches):
        statistics = self._statistics(
            matches
        )

        return {
            "matches": len(matches),

            "form": self._form(
                matches
            ),

            "goals": self._goals(
                matches
            ),

            "statistics": statistics,

            "derived": self._derived(
                matches,
                statistics,
            ),
        }

    # =========================================================
    # FORM
    # =========================================================

    def _form(self, matches):
        wins = 0
        draws = 0
        losses = 0

        for match in matches:
            result = self._result(match)

            if result == "W":
                wins += 1

            elif result == "D":
                draws += 1

            elif result == "L":
                losses += 1

        total = len(matches)

        points = (
            wins * 3
            + draws
        )

        return {
            "wins": wins,
            "draws": draws,
            "losses": losses,

            "points": points,

            "points_per_match": (
                points / total
                if total
                else 0
            ),

            "win_rate": (
                wins / total
                if total
                else 0
            ),

            "draw_rate": (
                draws / total
                if total
                else 0
            ),

            "loss_rate": (
                losses / total
                if total
                else 0
            ),
        }

    # =========================================================
    # GOALS
    # =========================================================

    def _goals(self, matches):
        goals_for = []
        goals_against = []

        clean_sheets = 0
        failed_to_score = 0

        for match in matches:
            if match.home_team_id == self.team.id:
                gf = match.home_score
                ga = match.away_score
            else:
                gf = match.away_score
                ga = match.home_score

            if gf is None or ga is None:
                continue

            goals_for.append(gf)
            goals_against.append(ga)

            if ga == 0:
                clean_sheets += 1

            if gf == 0:
                failed_to_score += 1

        total = len(goals_for)

        return {
            "goals_for": sum(goals_for),
            "goals_against": sum(goals_against),

            "goals_for_avg": (
                sum(goals_for) / total
                if total
                else 0
            ),

            "goals_against_avg": (
                sum(goals_against) / total
                if total
                else 0
            ),

            "goal_difference_avg": (
                (
                    sum(goals_for)
                    - sum(goals_against)
                ) / total
                if total
                else 0
            ),

            "clean_sheet_rate": (
                clean_sheets / total
                if total
                else 0
            ),

            "failed_to_score_rate": (
                failed_to_score / total
                if total
                else 0
            ),
        }

    # =========================================================
    # STATISTICS
    # =========================================================

    STATISTICS = {
        "expectedGoals": "expected_goals",

        "totalShotsOnGoal": "total_shots",
        "shotsOnGoal": "shots_on_target",
        "totalShotsInsideBox": "shots_inside_box",
        "totalShotsOutsideBox": "shots_outside_box",

        "bigChanceCreated": "big_chances",
        "bigChanceScored": "big_chances_scored",
        "bigChanceMissed": "big_chances_missed",

        "touchesInOppBox": "touches_penalty_area",
        "finalThirdEntries": "final_third_entries",
        "accurateThroughBall": "through_balls",

        "cornerKicks": "corners",
        "ballPossession": "possession",

        "accuratePasses": "accurate_passes",
        "passes": "passes",

        "ballRecovery": "recoveries",
        "interceptionWon": "interceptions",
        "totalTackle": "total_tackles",
        "totalClearance": "clearances",

        "fouls": "fouls",
        "yellowCards": "yellow_cards",
        "offsides": "offsides",
    }

    def _statistics(self, matches):
        values = {
            output_name: []
            for output_name in self.STATISTICS.values()
        }

        for match in matches:
            item_map = self._get_match_statistics(
                match
            )

            for sofa_key, output_name in (
                self.STATISTICS.items()
            ):
                item = item_map.get(sofa_key)

                if not item:
                    continue

                value = self._team_value(
                    match,
                    item,
                )

                if value is not None:
                    values[output_name].append(
                        value
                    )

        result = {}

        for key, numbers in values.items():
            result[key] = {
                "count": len(numbers),
                "avg": (
                    sum(numbers) / len(numbers)
                    if numbers
                    else None
                ),
            }

        return result

    # =========================================================
    # DERIVED
    # =========================================================

    def _derived(
        self,
        matches,
        statistics=None,
    ):
        if statistics is None:
            statistics = self._statistics(
                matches
            )

        total_shots = self._avg(
            statistics,
            "total_shots",
        )

        shots_on_target = self._avg(
            statistics,
            "shots_on_target",
        )

        expected_goals = self._avg(
            statistics,
            "expected_goals",
        )

        big_chances = self._avg(
            statistics,
            "big_chances",
        )

        big_chances_scored = self._avg(
            statistics,
            "big_chances_scored",
        )

        accurate_passes = self._avg(
            statistics,
            "accurate_passes",
        )

        passes = self._avg(
            statistics,
            "passes",
        )

        goals = self._goals(
            matches
        )

        possession = self._avg(
            statistics,
            "possession",
        )

        interceptions = self._avg(
            statistics,
            "interceptions",
        )

        tackles = self._avg(
            statistics,
            "total_tackles",
        )

        clearances = self._avg(
            statistics,
            "clearances",
        )

        recoveries = self._avg(
            statistics,
            "recoveries",
        )

        return {
            "shot_accuracy": self._ratio(
                shots_on_target,
                total_shots,
            ),

            "xg_per_shot": self._ratio(
                expected_goals,
                total_shots,
            ),

            "goals_per_shot": self._ratio(
                goals["goals_for_avg"],
                total_shots,
            ),

            "goals_per_shot_on_target":
                self._ratio(
                    goals["goals_for_avg"],
                    shots_on_target,
                ),

            "big_chance_conversion":
                self._ratio(
                    big_chances_scored,
                    big_chances,
                ),

            "pass_accuracy": self._ratio(
                accurate_passes,
                passes,
            ),

            "possession": possession,

            "interceptions_per_match":
                interceptions,

            "tackles_per_match":
                tackles,

            "clearances_per_match":
                clearances,

            "recoveries_per_match":
                recoveries,
        }

    # =========================================================
    # RAW STATISTICS
    # =========================================================

    def _get_match_statistics(self, match):

        prefetched = getattr(
            match,
            "_statistics_raw",
            None,
        )

        if prefetched is not None:

            if not prefetched:
                return {}

            raw = prefetched[0]

        else:

            try:
                raw = RawMatchData.objects.get(
                    match=match,
                    data_type=(
                        RawMatchData.DataType.STATISTICS
                    ),
                )

            except RawMatchData.DoesNotExist:
                return {}

        periods = raw.data.get(
            "statistics",
            [],
        )

        all_period = next(
            (
                period
                for period in periods
                if period.get("period") == "ALL"
            ),
            None,
        )

        if not all_period:
            return {}

        result = {}

        for group in all_period.get(
            "groups",
            [],
        ):
            for item in group.get(
                "statisticsItems",
                [],
            ):
                key = item.get("key")

                if key:
                    result[key] = item

        return result

    # =========================================================
    # HELPERS
    # =========================================================

    def _team_value(self, match, item):
        if match.home_team_id == self.team.id:
            value = item.get("homeValue")
        else:
            value = item.get("awayValue")

        if value is None:
            return None

        try:
            return float(value)
        except (
            TypeError,
            ValueError,
        ):
            return None

    def _result(self, match):
        if match.home_team_id == self.team.id:
            team_score = match.home_score
            opponent_score = match.away_score
        else:
            team_score = match.away_score
            opponent_score = match.home_score

        if (
            team_score is None
            or opponent_score is None
        ):
            return None

        if team_score > opponent_score:
            return "W"

        if team_score == opponent_score:
            return "D"

        return "L"

    @staticmethod
    def _avg(statistics, key):
        value = statistics.get(key, {})

        return value.get("avg")

    @staticmethod
    def _ratio(numerator, denominator):
        if (
            numerator is None
            or denominator is None
            or denominator == 0
        ):
            return None

        return numerator / denominator