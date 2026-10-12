"""Post-holdout target universe.

This module intentionally does NOT modify the frozen Arena v1 dataset.

Arena v1 remains bounded by ARCHIVE_HOLDOUT_END.
This loader exists only for later temporal validation using matches that
finished after that boundary.
"""

from football.models import Match

from .config import HISTORY_START
from .dataset import ArenaTarget


def finished_matches_until(as_of):
    """
    Return the same type of football universe used by Arena v1,
    but extend the upper boundary to ``as_of``.

    Important:
    - only status='finished'
    - final scores required
    - same chronological ordering as the frozen Arena dataset
    """
    return (
        Match.objects
        .filter(
            status="finished",
            start_timestamp__gte=HISTORY_START,
            start_timestamp__lt=as_of,
            home_score__isnull=False,
            away_score__isnull=False,
        )
        .only(
            "id",
            "start_timestamp",
            "home_team_id",
            "away_team_id",
            "tournament_id",
            "season_id",
            "home_score",
            "away_score",
        )
        .order_by(
            "start_timestamp",
            "id",
        )
    )


def build_post_holdout_targets(as_of):
    """
    Build ArenaTarget objects through ``as_of``.

    Historical matches before 2026-09-01 are needed to reconstruct model
    state. The caller decides which later interval is actually evaluated.
    """
    return [
        ArenaTarget(
            match_id=match.id,
            kickoff=match.start_timestamp,
            home_team_id=match.home_team_id,
            away_team_id=match.away_team_id,
            tournament_id=match.tournament_id,
            season_id=match.season_id,
            home_score=int(
                match.home_score
            ),
            away_score=int(
                match.away_score
            ),
        )
        for match in finished_matches_until(
            as_of
        ).iterator(
            chunk_size=5000
        )
    ]
