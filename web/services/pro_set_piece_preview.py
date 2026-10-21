"""PRO corners/cards preview sourced from saved, strictly matched prior data."""
from datetime import timedelta

from django.utils import timezone

from football.models import Match
from predictions.services.pro_set_piece_counts import (
    HISTORY_DAYS, SETTLEMENT_GAP, predict_from_history,
)
from predictions.services.pro_set_piece_history import (
    FINISHED, load_set_piece_rows,
)


def set_piece_preview(match, *, as_of=None):
    """Read-only reconstructed candidate from prior settled same-league games.

    Historical match pages are retrospective, not a saved pre-match issuance.
    No current-match stats, provider HTTP, or future matches can enter input.
    """
    kickoff = match.start_timestamp
    if kickoff is None or kickoff.tzinfo is None:
        return None
    as_of = as_of or min(timezone.now(), kickoff)
    if as_of.tzinfo is None or as_of > kickoff:
        return None
    cutoff = min(kickoff - SETTLEMENT_GAP, as_of)
    older = (
        Match.objects.filter(
            tournament_id=match.tournament_id,
            status__in=FINISHED,
            home_score__isnull=False,
            away_score__isnull=False,
            start_timestamp__gte=kickoff - timedelta(days=HISTORY_DAYS),
            start_timestamp__lt=cutoff,
        )
        .exclude(pk=match.pk)
        .order_by("-start_timestamp", "-pk")
        .only("id", "start_timestamp", "tournament_id",
              "home_team_id", "away_team_id")
    )
    history, _sources = load_set_piece_rows(older, limit=600)
    return predict_from_history(
        history, home_id=match.home_team_id, away_id=match.away_team_id,
        kickoff=kickoff, as_of=as_of,
    )
