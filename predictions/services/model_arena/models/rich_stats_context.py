"""FP4A Rich-Stats Specialist features.

Extends FP3 contextual features with leakage-safe rolling team profiles
built only from historical matches that have a complete core statistics
record.

This is intentionally a specialist feature pack. It is NOT intended to
replace FP3 for matches without sufficient rich-stat history.
"""

from collections import defaultdict, deque
from datetime import timedelta

import numpy as np

from football.models import Match

from ..config import (
    DEVELOPMENT_END,
    HISTORY_START,
)
from .context_features import (
    FEATURE_NAMES as FP3_FEATURE_NAMES,
    ContextFeatureState,
)


FEATURE_PACK = "FP4A_RICH_STATS_SPECIALIST"

RICH_WINDOW = 5
ELIGIBILITY_MIN_MATCHES = 3
ELIGIBILITY_DAYS = 365


SOURCE_METRICS = (
    "shots",
    "shots_on_goal",
    "shots_inside_box",
    "possession",
    "corners",
    "passes",
    "passes_accurate",
)

RICH_METRICS = (
    "shots",
    "shots_on_goal",
    "shots_inside_box",
    "possession",
    "corners",
    "passes",
    "passes_accurate",
    "pass_accuracy",
)


def _rich_feature_names():
    names = [
        "home_rich_count_365",
        "away_rich_count_365",
        "home_rich_days_since",
        "away_rich_days_since",
    ]

    for metric in RICH_METRICS:
        names.extend(
            [
                f"home_{metric}_for5",
                f"home_{metric}_against5",
                f"away_{metric}_for5",
                f"away_{metric}_against5",
                f"home_{metric}_vs_away_defense",
                f"away_{metric}_vs_home_defense",
            ]
        )

    return tuple(names)


RICH_FEATURE_NAMES = (
    _rich_feature_names()
)

FEATURE_NAMES = (
    FP3_FEATURE_NAMES
    + RICH_FEATURE_NAMES
)


def _safe_pass_accuracy(
    accurate,
    passes,
):
    if passes is None:
        return np.nan

    passes = float(
        passes
    )

    if passes <= 0.0:
        return np.nan

    return (
        float(accurate)
        / passes
        * 100.0
    )


def _team_vector(
    row,
    prefix,
):
    passes = row[
        f"{prefix}_passes"
    ]

    accurate = row[
        f"{prefix}_passes_accurate"
    ]

    return np.asarray(
        [
            float(
                row[
                    f"{prefix}_shots"
                ]
            ),
            float(
                row[
                    f"{prefix}_shots_on_goal"
                ]
            ),
            float(
                row[
                    f"{prefix}_shots_inside_box"
                ]
            ),
            float(
                row[
                    f"{prefix}_possession"
                ]
            ),
            float(
                row[
                    f"{prefix}_corners"
                ]
            ),
            float(
                passes
            ),
            float(
                accurate
            ),
            _safe_pass_accuracy(
                accurate,
                passes,
            ),
        ],
        dtype=float,
    )


def load_complete_fp4a_stats(end=DEVELOPMENT_END):
    """
    Load complete historical FP4A rows through Development end.

    Only core raw fields are required. passes_pct is deliberately NOT
    trusted; pass accuracy is calculated from passes_accurate / passes.
    """

    StatsModel = (
        Match._meta
        .get_field(
            "normalized_statistics"
        )
        .related_model
    )

    filters = {
        "match__status": "finished",
        "match__start_timestamp__gte": (
            HISTORY_START
        ),
        "match__start_timestamp__lt": (
            end
        ),
        "match__home_score__isnull": False,
        "match__away_score__isnull": False,
    }

    value_fields = [
        "match_id",
    ]

    for metric in SOURCE_METRICS:
        filters[
            f"home_{metric}__isnull"
        ] = False

        filters[
            f"away_{metric}__isnull"
        ] = False

        value_fields.extend(
            [
                f"home_{metric}",
                f"away_{metric}",
            ]
        )

    stats_by_match = {}

    queryset = (
        StatsModel.objects
        .filter(
            **filters
        )
        .values(
            *value_fields
        )
        .order_by(
            "match__start_timestamp",
            "match_id",
        )
    )

    for row in queryset.iterator(
        chunk_size=5000
    ):
        stats_by_match[
            int(
                row["match_id"]
            )
        ] = {
            "home": _team_vector(
                row,
                "home",
            ),
            "away": _team_vector(
                row,
                "away",
            ),
        }

    return stats_by_match


def _mean_vectors(
    entries,
    index,
):
    values = [
        entry[index]
        for entry in entries
    ]

    matrix = np.asarray(
        values,
        dtype=float,
    )

    with np.errstate(
        invalid="ignore",
    ):
        return np.nanmean(
            matrix,
            axis=0,
        )


class RichStatsFeatureState(
    ContextFeatureState
):
    """
    FP3 state + historical rich-stat team profiles.

    History entry:
        (
            kickoff,
            team_stats_for,
            opponent_stats_against
        )

    Same-kickoff leakage protection is handled by the Arena runner:
    all target features in a kickoff batch are built before any target
    from that batch updates this state.
    """

    def __init__(
        self,
        stats_by_match,
    ):
        super().__init__()

        self.stats_by_match = (
            stats_by_match
        )

        self.rich_history = defaultdict(
            deque
        )

    def _prune(
        self,
        team_id,
        kickoff,
    ):
        history = self.rich_history[
            team_id
        ]

        cutoff = (
            kickoff
            - timedelta(
                days=ELIGIBILITY_DAYS
            )
        )

        while (
            history
            and history[0][0]
            < cutoff
        ):
            history.popleft()

        return history

    def eligibility_counts(
        self,
        target,
    ):
        home = self._prune(
            target.home_team_id,
            target.kickoff,
        )

        away = self._prune(
            target.away_team_id,
            target.kickoff,
        )

        return (
            len(home),
            len(away),
        )

    def is_eligible(
        self,
        target,
    ):
        home_n, away_n = (
            self.eligibility_counts(
                target
            )
        )

        return (
            home_n
            >= ELIGIBILITY_MIN_MATCHES
            and away_n
            >= ELIGIBILITY_MIN_MATCHES
        )

    @staticmethod
    def _days_since(
        history,
        kickoff,
    ):
        if not history:
            return np.nan

        return max(
            0.0,
            (
                kickoff
                - history[-1][0]
            ).total_seconds()
            / 86400.0,
        )

    def build(
        self,
        target,
    ):
        if not self.is_eligible(
            target
        ):
            raise ValueError(
                "FP4A build requested for "
                "ineligible target"
            )

        fp3 = super().build(
            target
        )

        home_history = list(
            self.rich_history[
                target.home_team_id
            ]
        )

        away_history = list(
            self.rich_history[
                target.away_team_id
            ]
        )

        home_recent = (
            home_history[
                -RICH_WINDOW:
            ]
        )

        away_recent = (
            away_history[
                -RICH_WINDOW:
            ]
        )

        # entry[1] = stats produced by team
        # entry[2] = stats produced by opponent
        home_for = _mean_vectors(
            home_recent,
            1,
        )

        home_against = (
            _mean_vectors(
                home_recent,
                2,
            )
        )

        away_for = _mean_vectors(
            away_recent,
            1,
        )

        away_against = (
            _mean_vectors(
                away_recent,
                2,
            )
        )

        rich = [
            float(
                len(
                    home_history
                )
            ),
            float(
                len(
                    away_history
                )
            ),
            self._days_since(
                home_history,
                target.kickoff,
            ),
            self._days_since(
                away_history,
                target.kickoff,
            ),
        ]

        for index, metric in enumerate(
            RICH_METRICS
        ):
            hf = float(
                home_for[index]
            )

            ha = float(
                home_against[index]
            )

            af = float(
                away_for[index]
            )

            aa = float(
                away_against[index]
            )

            rich.extend(
                [
                    hf,
                    ha,
                    af,
                    aa,

                    # How home production compares
                    # with what away normally allows.
                    hf - aa,

                    # How away production compares
                    # with what home normally allows.
                    af - ha,
                ]
            )

        return (
            tuple(
                fp3
            )
            + tuple(
                rich
            )
        )

    def update(
        self,
        target,
    ):
        # Keep FP3 state exactly aligned.
        super().update(
            target
        )

        stats = self.stats_by_match.get(
            target.match_id
        )

        if stats is None:
            return

        home_vector = stats[
            "home"
        ]

        away_vector = stats[
            "away"
        ]

        self.rich_history[
            target.home_team_id
        ].append(
            (
                target.kickoff,
                home_vector,
                away_vector,
            )
        )

        self.rich_history[
            target.away_team_id
        ].append(
            (
                target.kickoff,
                away_vector,
                home_vector,
            )
        )
