"""Offline canonical-identity adapter for PRO corners/yellow-card counts.

The match page never requests provider HTTP or trains on live/future stats.
"""
from datetime import timedelta

from football.models import MatchStatistics
from predictions.services.pro_set_piece_counts import (
    HISTORY_DAYS, SETTLEMENT_GAP, predict_from_history,
)


def set_piece_preview(match):
    """Read-only reconstruction using completed earlier matches in this league.

    For historical fixtures the calculation is *retrospective* as-of kickoff,
    not a claim that the prediction was saved at the original kickoff.
    """
    kickoff = match.start_timestamp
    if kickoff is None or kickoff.tzinfo is None:
        return None
    older = (
        MatchStatistics.objects.filter(
            provider="api_football",
            match__tournament_id=match.tournament_id,
            match__status__in=("FT", "AET", "PEN"),
            match__home_score__isnull=False,
            match__away_score__isnull=False,
            match__start_timestamp__gte=kickoff - timedelta(days=HISTORY_DAYS),
            match__start_timestamp__lt=kickoff - SETTLEMENT_GAP,
        )
        .exclude(match_id=match.pk)
        .order_by("-match__start_timestamp", "-match_id")
        .values(
            "match_id", "match__start_timestamp",
            "match__home_team_id", "match__away_team_id",
            "home_corners", "away_corners",
            "home_yellow_cards", "away_yellow_cards",
        )[:600]
    )
    rows = [
        {
            "match_id": item["match_id"],
            "kickoff": item["match__start_timestamp"],
            "home_team_id": item["match__home_team_id"],
            "away_team_id": item["match__away_team_id"],
            "home_corners": item["home_corners"],
            "away_corners": item["away_corners"],
            "home_yellow_cards": item["home_yellow_cards"],
            "away_yellow_cards": item["away_yellow_cards"],
        }
        for item in older
    ]
    return predict_from_history(
        rows, home_id=match.home_team_id, away_id=match.away_team_id,
        kickoff=kickoff,
    )
