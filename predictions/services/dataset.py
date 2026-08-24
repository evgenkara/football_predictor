import csv
from pathlib import Path

from football.models import Match
from football.services.match_features import MatchFeatureBuilder
from football.services.elo import EloTracker


class DatasetBuilder:
    """
    Builds a pre-match ML dataset.

    Target matches belong to the selected tournament/season.
    Features are calculated strictly BEFORE each target match
    by MatchFeatureBuilder / TeamFeatureBuilder.
    """

    WINDOWS = (
        "last_5",
        "last_10",
        "last_20",
    )

    FEATURE_PATHS = {
        # History availability
        "matches": (
            "matches",
        ),

        # Form
        "ppm": (
            "form",
            "points_per_match",
        ),
        "win_rate": (
            "form",
            "win_rate",
        ),
        "draw_rate": (
            "form",
            "draw_rate",
        ),
        "loss_rate": (
            "form",
            "loss_rate",
        ),

        # Goals
        "goals_for": (
            "goals",
            "goals_for_avg",
        ),
        "goals_against": (
            "goals",
            "goals_against_avg",
        ),
        "goal_diff": (
            "goals",
            "goal_difference_avg",
        ),
        "clean_sheet_rate": (
            "goals",
            "clean_sheet_rate",
        ),
        "failed_to_score_rate": (
            "goals",
            "failed_to_score_rate",
        ),

        # SofaScore statistics
        "xg": (
            "xg",
        ),
        "shots": (
            "total_shots",
        ),
        "shots_on_target": (
            "shots_on_target",
        ),
        "big_chances": (
            "big_chances",
        ),
        "possession": (
            "possession",
        ),
        "corners": (
            "corners",
        ),

        # Derived
        "shot_accuracy": (
            "shot_accuracy",
        ),
        "pass_accuracy": (
            "pass_accuracy",
        ),

        # Coverage indicators
        "xg_count": (
            "statistics",
            "expected_goals",
            "count",
        ),
        "shots_count": (
            "statistics",
            "total_shots",
            "count",
        ),
    }

    def __init__(
        self,
        tournament_id: int,
        season_id: int,
        min_history: int = 5,
    ):
        self.tournament_id = tournament_id
        self.season_id = season_id
        self.min_history = min_history

    # =====================================================
    # PUBLIC
    # =====================================================

    def build(
        self,
        limit: int | None = None,
    ):
        queryset = (
            Match.objects
            .filter(
                tournament__sofascore_id=self.tournament_id,
                season__sofascore_id=self.season_id,
                status="finished",
                home_score__isnull=False,
                away_score__isnull=False,
            )
            .select_related(
                "home_team",
                "away_team",
                "season",
                "tournament",
            )
            .order_by("start_timestamp")
        )

        if limit is not None:
            queryset = queryset[:limit]

        rows = []

        skipped_history = 0
        failed = 0

        matches = list(queryset)

        if not matches:
            return {
                "rows": [],
                "created": 0,
                "skipped_history": 0,
                "failed": 0,
            }

        elo = self._build_elo_tracker(
            before=matches[0].start_timestamp
        )

        for index, match in enumerate(
            matches,
            start=1,
        ):
            elo_features = elo.features(
                match.home_team_id,
                match.away_team_id,
            )

            try:
                row = self._build_row(
                    match
                )

                if row is None:
                    skipped_history += 1

                else:
                    row.update(
                        elo_features
                    )

                    rows.append(row)

                    print(
                        f"[{index}] "
                        f"{match.start_timestamp.date()} | "
                        f"{match.home_team.name} - "
                        f"{match.away_team.name} | "
                        f"ELO "
                        f"{elo_features['elo_home']:.0f}-"
                        f"{elo_features['elo_away']:.0f} | OK"
                    )

            except Exception as exc:
                failed += 1

                print(
                    f"[{index}] "
                    f"{match.sofascore_id} | "
                    f"FAILED: {exc}"
                )

            finally:
                # ONLY AFTER pre-match features were generated.
                elo.update(match)

        return {
            "rows": rows,
            "created": len(rows),
            "skipped_history": skipped_history,
            "failed": failed,
        }

    def export_csv(
        self,
        output_path,
        limit: int | None = None,
    ):
        result = self.build(
            limit=limit,
        )

        rows = result["rows"]

        if not rows:
            raise ValueError(
                "Dataset contains no rows."
            )

        path = Path(output_path)

        path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        fieldnames = list(
            rows[0].keys()
        )

        with path.open(
            "w",
            newline="",
            encoding="utf-8",
        ) as file:
            writer = csv.DictWriter(
                file,
                fieldnames=fieldnames,
            )

            writer.writeheader()
            writer.writerows(rows)

        result["output"] = str(path)
        result["columns"] = len(fieldnames)

        return result

    # =====================================================
    # ROW
    # =====================================================

    def _build_row(self, match):
        features = MatchFeatureBuilder(
            match
        ).build()

        home = features["home"]
        away = features["away"]

        # Require at least N previous overall matches
        # for BOTH teams.
        home_history = (
            home["overall"]["last_20"]["matches"]
        )

        away_history = (
            away["overall"]["last_20"]["matches"]
        )

        if (
            home_history < self.min_history
            or away_history < self.min_history
        ):
            print(
                f"[SKIP HISTORY] "
                f"{match.home_team.name}={home_history}, "
                f"{match.away_team.name}={away_history}"
            )

            return None

        row = {
            # ---------------------------------------------
            # Metadata — NOT necessarily model features.
            # ---------------------------------------------
            "match_id": match.id,
            "sofascore_id": match.sofascore_id,

            "start_timestamp": (
                match.start_timestamp.isoformat()
            ),

            "season_id": match.season.sofascore_id,

            "home_team_id": match.home_team_id,
            "away_team_id": match.away_team_id,

            "home_team": match.home_team.name,
            "away_team": match.away_team.name,
        }

        # ---------------------------------------------
        # Overall form
        # ---------------------------------------------

        for window in self.WINDOWS:

            home_window = (
                home["overall"][window]
            )

            away_window = (
                away["overall"][window]
            )

            self._add_pair(
                row=row,
                prefix="overall",
                window=window,
                home_window=home_window,
                away_window=away_window,
            )

        # ---------------------------------------------
        # Venue form:
        #
        # HOME team's previous HOME matches
        # versus
        # AWAY team's previous AWAY matches
        # ---------------------------------------------

        for window in self.WINDOWS:

            home_window = (
                home["home"][window]
            )

            away_window = (
                away["away"][window]
            )

            self._add_pair(
                row=row,
                prefix="venue",
                window=window,
                home_window=home_window,
                away_window=away_window,
            )

        # ---------------------------------------------
        # LABELS
        # ---------------------------------------------

        home_score = match.home_score
        away_score = match.away_score

        total_goals = (
            home_score + away_score
        )

        goal_difference = (
            home_score - away_score
        )

        if home_score > away_score:
            result = "H"
        elif home_score < away_score:
            result = "A"
        else:
            result = "D"

        row.update({
            # Raw targets.
            "target_home_goals": home_score,
            "target_away_goals": away_score,
            "target_total_goals": total_goals,
            "target_goal_difference": goal_difference,

            # 1X2
            "target_result": result,
            "target_home_win": int(
                result == "H"
            ),
            "target_draw": int(
                result == "D"
            ),
            "target_away_win": int(
                result == "A"
            ),

            # Both teams to score.
            "target_btts": int(
                home_score > 0
                and away_score > 0
            ),

            # Match totals.
            "target_over_1_5": int(
                total_goals > 1.5
            ),
            "target_over_2_5": int(
                total_goals > 2.5
            ),
            "target_over_3_5": int(
                total_goals > 3.5
            ),

            # Individual totals.
            "target_home_over_0_5": int(
                home_score > 0.5
            ),
            "target_home_over_1_5": int(
                home_score > 1.5
            ),
            "target_home_over_2_5": int(
                home_score > 2.5
            ),

            "target_away_over_0_5": int(
                away_score > 0.5
            ),
            "target_away_over_1_5": int(
                away_score > 1.5
            ),
            "target_away_over_2_5": int(
                away_score > 2.5
            ),
        })

        return row

    # =====================================================
    # FEATURE PAIRS
    # =====================================================

    def _add_pair(
        self,
        row,
        prefix,
        window,
        home_window,
        away_window,
    ):
        short_window = window.replace(
            "last_",
            "l",
        )

        for (
            feature_name,
            path,
        ) in self.FEATURE_PATHS.items():

            home_value = self._get_value(
                home_window,
                path,
            )

            away_value = self._get_value(
                away_window,
                path,
            )

            base = (
                f"{prefix}_"
                f"{short_window}_"
                f"{feature_name}"
            )

            row[
                f"home_{base}"
            ] = home_value

            row[
                f"away_{base}"
            ] = away_value

            # Difference is useful for many models.
            if (
                isinstance(
                    home_value,
                    (int, float),
                )
                and not isinstance(
                    home_value,
                    bool,
                )
                and isinstance(
                    away_value,
                    (int, float),
                )
                and not isinstance(
                    away_value,
                    bool,
                )
            ):
                row[
                    f"diff_{base}"
                ] = (
                    home_value
                    - away_value
                )
            else:
                row[
                    f"diff_{base}"
                ] = None

    # =====================================================
    # HELPERS
    # =====================================================

    @staticmethod
    def _get_value(
        data,
        path,
    ):
        value = data

        for key in path:

            if not isinstance(
                value,
                dict,
            ):
                return None

            value = value.get(key)

            if value is None:
                return None

        return value

    def _build_elo_tracker(
        self,
        before,
    ):
        tracker = EloTracker()

        history = (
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

        for match in history:
            tracker.update(match)

        return tracker
