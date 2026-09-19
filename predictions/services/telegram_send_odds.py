"""Read-only capture of the predicted-outcome 1X2 price at customer send time."""

from math import isfinite

from predictions.models import ApiFootballOddsSnapshot
from predictions.services.official_picks import extract_match_winner_consensus


def telegram_market(snapshot, now):
    for odds_snapshot in (ApiFootballOddsSnapshot.objects.filter(
            match_id=snapshot.match_id, available=True,
            captured_at__lte=now, captured_at__lt=snapshot.kickoff,
    ).order_by("-captured_at", "-pk")):
        consensus = extract_match_winner_consensus(odds_snapshot)
        if consensus is None:
            continue
        odds = consensus["odds"].get(snapshot.predicted_outcome)
        try:
            odds = float(odds)
        except (TypeError, ValueError):
            continue
        if isfinite(odds) and odds > 1:
            return {"odds": odds}
    return None
