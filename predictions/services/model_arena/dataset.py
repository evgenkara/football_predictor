"""Canonical target universe for Magicscore Model Arena."""

from football.models import Match, MatchStatistics

from .config import (
    ARCHIVE_HOLDOUT_END,
    ARCHIVE_HOLDOUT_START,
    DEVELOPMENT_END,
    DEVELOPMENT_START,
    HISTORY_START,
    PROVIDER,
    TRAIN_END,
    TRAIN_START,
)
from .interfaces import ArenaTarget


def finished_matches():
    """
    Canonical chronological match universe.

    Targets are based on Match/result availability, not on the presence
    of normalized RAW statistics. This lets Arena measure model coverage
    instead of silently removing difficult rows.
    """
    return (
        Match.objects.filter(
            status="finished",
            start_timestamp__gte=HISTORY_START,
            start_timestamp__lt=ARCHIVE_HOLDOUT_END,
            home_score__isnull=False,
            away_score__isnull=False,
        )
        .select_related(
            "home_team",
            "away_team",
            "tournament",
            "season",
        )
        .order_by("start_timestamp", "id")
    )


def build_targets():
    return [
        ArenaTarget(
            match_id=match.id,
            kickoff=match.start_timestamp,
            home_team_id=match.home_team_id,
            away_team_id=match.away_team_id,
            tournament_id=match.tournament_id,
            season_id=match.season_id,
            home_score=int(match.home_score),
            away_score=int(match.away_score),
        )
        for match in finished_matches().iterator(chunk_size=5000)
    ]


def period_name(kickoff):
    if TRAIN_START <= kickoff < TRAIN_END:
        return "train"
    if DEVELOPMENT_START <= kickoff < DEVELOPMENT_END:
        return "development"
    if ARCHIVE_HOLDOUT_START <= kickoff < ARCHIVE_HOLDOUT_END:
        return "archive_holdout"
    return "history"


def partition_targets(targets):
    result = {
        "history": [],
        "train": [],
        "development": [],
        "archive_holdout": [],
    }
    for target in targets:
        result[period_name(target.kickoff)].append(target)
    return result


def statistics_match_ids():
    """
    Matches that currently have normalized API-Football statistics.

    This is descriptive coverage only. Missing statistics do not remove
    a match from the canonical Arena target universe.
    """
    return set(
        MatchStatistics.objects.filter(
            provider=PROVIDER,
            match__start_timestamp__gte=HISTORY_START,
            match__start_timestamp__lt=ARCHIVE_HOLDOUT_END,
        )
        .values_list("match_id", flat=True)
        .distinct()
        .iterator(chunk_size=10000)
    )
