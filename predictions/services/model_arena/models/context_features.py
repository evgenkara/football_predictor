"""FP3: contextual leakage-safe football features for Model Arena."""

from collections import defaultdict, deque
from datetime import timedelta

import numpy as np

from .poisson import (
    FEATURE_NAMES as FP2_FEATURE_NAMES,
    FORM_WINDOW,
    PoissonFeatureState,
)


CONTEXT_WINDOW = 5

FEATURE_PACK = "FP3_CONTEXT"

CONTEXT_FEATURE_NAMES = (
    "home_days_since_last",
    "away_days_since_last",
    "rest_days_diff",

    "home_matches_last14",
    "away_matches_last14",
    "home_matches_last30",
    "away_matches_last30",
    "home_matches_last60",
    "away_matches_last60",
    "activity_30_diff",

    "home_home_form",
    "away_away_form",
    "venue_form_diff",

    "home_home_goals_for",
    "home_home_goals_against",
    "away_away_goals_for",
    "away_away_goals_against",

    "home_recent_goal_diff",
    "away_recent_goal_diff",
    "recent_goal_diff_gap",

    "home_recent_opp_elo",
    "away_recent_opp_elo",
    "schedule_strength_diff",

    "home_elo_residual_form",
    "away_elo_residual_form",
    "elo_residual_diff",

    "overall_form_diff",

    "home_attack_vs_away_defense",
    "away_attack_vs_home_defense",

    "home_venue_attack_vs_away_defense",
    "away_venue_attack_vs_home_defense",
)

FEATURE_NAMES = (
    FP2_FEATURE_NAMES
    + CONTEXT_FEATURE_NAMES
)


def _mean(values, default=np.nan):
    if not values:
        return float(default)

    return float(
        sum(values) / len(values)
    )


class ContextFeatureState(PoissonFeatureState):
    """
    Extends FP2 with contextual football state.

    All values are calculated from matches whose results
    were known strictly before the target kickoff.
    """

    def __init__(self):
        super().__init__()

        self.last_match = {}

        self.activity = defaultdict(deque)

        self.home_venue_form = defaultdict(
            lambda: deque(maxlen=CONTEXT_WINDOW)
        )
        self.away_venue_form = defaultdict(
            lambda: deque(maxlen=CONTEXT_WINDOW)
        )

        self.home_venue_gf = defaultdict(
            lambda: deque(maxlen=CONTEXT_WINDOW)
        )
        self.home_venue_ga = defaultdict(
            lambda: deque(maxlen=CONTEXT_WINDOW)
        )

        self.away_venue_gf = defaultdict(
            lambda: deque(maxlen=CONTEXT_WINDOW)
        )
        self.away_venue_ga = defaultdict(
            lambda: deque(maxlen=CONTEXT_WINDOW)
        )

        self.recent_opponent_elo = defaultdict(
            lambda: deque(maxlen=CONTEXT_WINDOW)
        )

        self.elo_residual = defaultdict(
            lambda: deque(maxlen=CONTEXT_WINDOW)
        )

    def _activity_counts(
        self,
        team_id,
        kickoff,
    ):
        history = self.activity[
            team_id
        ]

        cutoff_60 = (
            kickoff
            - timedelta(days=60)
        )

        while (
            history
            and history[0] < cutoff_60
        ):
            history.popleft()

        return (
            sum(
                timestamp
                >= kickoff
                - timedelta(days=14)
                for timestamp in history
            ),
            sum(
                timestamp
                >= kickoff
                - timedelta(days=30)
                for timestamp in history
            ),
            len(history),
        )

    def _days_since_last(
        self,
        team_id,
        kickoff,
    ):
        previous = self.last_match.get(
            team_id
        )

        if previous is None:
            return np.nan

        return max(
            0.0,
            (
                kickoff - previous
            ).total_seconds()
            / 86400.0,
        )

    def build(self, target):
        base_values = super().build(
            target
        )

        base = dict(
            zip(
                FP2_FEATURE_NAMES,
                base_values,
            )
        )

        home_id = target.home_team_id
        away_id = target.away_team_id
        kickoff = target.kickoff

        home_days = self._days_since_last(
            home_id,
            kickoff,
        )
        away_days = self._days_since_last(
            away_id,
            kickoff,
        )

        home_14, home_30, home_60 = (
            self._activity_counts(
                home_id,
                kickoff,
            )
        )

        away_14, away_30, away_60 = (
            self._activity_counts(
                away_id,
                kickoff,
            )
        )

        home_home_form = _mean(
            self.home_venue_form.get(
                home_id
            ),
            0.5,
        )

        away_away_form = _mean(
            self.away_venue_form.get(
                away_id
            ),
            0.5,
        )

        tournament_home_rate = (
            base[
                "tournament_home_goal_rate"
            ]
        )

        tournament_away_rate = (
            base[
                "tournament_away_goal_rate"
            ]
        )

        home_home_gf = _mean(
            self.home_venue_gf.get(
                home_id
            ),
            tournament_home_rate,
        )

        home_home_ga = _mean(
            self.home_venue_ga.get(
                home_id
            ),
            tournament_away_rate,
        )

        away_away_gf = _mean(
            self.away_venue_gf.get(
                away_id
            ),
            tournament_away_rate,
        )

        away_away_ga = _mean(
            self.away_venue_ga.get(
                away_id
            ),
            tournament_home_rate,
        )

        home_goal_diff = (
            base[
                "home_recent_goals_for"
            ]
            - base[
                "home_recent_goals_against"
            ]
        )

        away_goal_diff = (
            base[
                "away_recent_goals_for"
            ]
            - base[
                "away_recent_goals_against"
            ]
        )

        home_opp_elo = _mean(
            self.recent_opponent_elo.get(
                home_id
            )
        )

        away_opp_elo = _mean(
            self.recent_opponent_elo.get(
                away_id
            )
        )

        home_residual = _mean(
            self.elo_residual.get(
                home_id
            ),
            0.0,
        )

        away_residual = _mean(
            self.elo_residual.get(
                away_id
            ),
            0.0,
        )

        schedule_strength_diff = (
            (
                home_opp_elo
                - base["home_elo"]
            )
            - (
                away_opp_elo
                - base["away_elo"]
            )
            if (
                np.isfinite(home_opp_elo)
                and np.isfinite(
                    away_opp_elo
                )
            )
            else np.nan
        )

        rest_diff = (
            home_days - away_days
            if (
                np.isfinite(home_days)
                and np.isfinite(
                    away_days
                )
            )
            else np.nan
        )

        context = (
            home_days,
            away_days,
            rest_diff,

            float(home_14),
            float(away_14),
            float(home_30),
            float(away_30),
            float(home_60),
            float(away_60),
            float(
                home_30 - away_30
            ),

            home_home_form,
            away_away_form,
            (
                home_home_form
                - away_away_form
            ),

            home_home_gf,
            home_home_ga,
            away_away_gf,
            away_away_ga,

            home_goal_diff,
            away_goal_diff,
            (
                home_goal_diff
                - away_goal_diff
            ),

            home_opp_elo,
            away_opp_elo,
            schedule_strength_diff,

            home_residual,
            away_residual,
            (
                home_residual
                - away_residual
            ),

            (
                base[
                    "home_recent_form"
                ]
                - base[
                    "away_recent_form"
                ]
            ),

            (
                base[
                    "home_recent_goals_for"
                ]
                - base[
                    "away_recent_goals_against"
                ]
            ),

            (
                base[
                    "away_recent_goals_for"
                ]
                - base[
                    "home_recent_goals_against"
                ]
            ),

            (
                home_home_gf
                - away_away_ga
            ),

            (
                away_away_gf
                - home_home_ga
            ),
        )

        return (
            tuple(base_values)
            + tuple(context)
        )

    def update(self, target):
        home_id = target.home_team_id
        away_id = target.away_team_id

        home_elo = self.rating(
            home_id
        )

        away_elo = self.rating(
            away_id
        )

        expected_home = self.expected_home(
            home_id,
            away_id,
        )

        if target.outcome == 0:
            actual_home = 1.0
        elif target.outcome == 1:
            actual_home = 0.5
        else:
            actual_home = 0.0

        actual_away = (
            1.0 - actual_home
        )

        home_goals = float(
            target.home_score
        )
        away_goals = float(
            target.away_score
        )

        self.recent_opponent_elo[
            home_id
        ].append(
            away_elo
        )

        self.recent_opponent_elo[
            away_id
        ].append(
            home_elo
        )

        self.elo_residual[
            home_id
        ].append(
            actual_home
            - expected_home
        )

        self.elo_residual[
            away_id
        ].append(
            actual_away
            - (
                1.0
                - expected_home
            )
        )

        self.home_venue_form[
            home_id
        ].append(
            actual_home
        )

        self.away_venue_form[
            away_id
        ].append(
            actual_away
        )

        self.home_venue_gf[
            home_id
        ].append(
            home_goals
        )

        self.home_venue_ga[
            home_id
        ].append(
            away_goals
        )

        self.away_venue_gf[
            away_id
        ].append(
            away_goals
        )

        self.away_venue_ga[
            away_id
        ].append(
            home_goals
        )

        self.activity[
            home_id
        ].append(
            target.kickoff
        )

        self.activity[
            away_id
        ].append(
            target.kickoff
        )

        self.last_match[
            home_id
        ] = target.kickoff

        self.last_match[
            away_id
        ] = target.kickoff

        super().update(
            target
        )
