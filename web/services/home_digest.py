"""Bounded, read-only matchday digest for the public homepage.

The homepage only hydrates favorited competitions.  This service provides
small, server-rendered alternative links for otherwise quiet matchdays.
No provider HTTP, stored predictions, or hidden authenticated data.
"""
from datetime import timedelta

from football.models import Match

TODAY_LIMIT = 8
NEARBY_LIMIT = 5
FINISHED_CODES = ("FT", "AET", "PEN", "FINISHED", "finished")
NOT_UPCOMING_CODES = (
    "FT", "AET", "PEN", "FINISHED", "finished",
    "CANC", "CANCELLED", "ABD", "ABANDONED", "PST", "POSTPONED",
    "SUSP", "INT", "AWD", "WO",
)


def _linked_matches(ids):
    if not ids:
        return []
    rows = Match.objects.filter(pk__in=ids).select_related(
        "home_team", "away_team", "tournament",
    )
    indexed = {match.pk: match for match in rows}
    return [indexed[pk] for pk in ids if pk in indexed]


def _neighbors(start, end, favorites, *, upcoming):
    if upcoming:
        queryset = Match.objects.filter(
            start_timestamp__gte=end,
            start_timestamp__lt=end + timedelta(days=5),
        ).exclude(status__in=NOT_UPCOMING_CODES)
        ordering = ("start_timestamp", "pk")
    else:
        queryset = Match.objects.filter(
            start_timestamp__gte=start - timedelta(days=4),
            start_timestamp__lt=start,
            status__in=FINISHED_CODES,
        )
        ordering = ("-start_timestamp", "-pk")
    queryset = queryset.select_related("home_team", "away_team", "tournament")
    # Favor the user's leagues, but never leave an empty block when those
    # competitions have no fixtures in the adjacent calendar window.
    favorite_rows = list(
        queryset.filter(tournament_id__in=favorites)
        .order_by(*ordering)[:NEARBY_LIMIT]
    ) if favorites else []
    remaining = NEARBY_LIMIT - len(favorite_rows)
    if not remaining:
        return favorite_rows
    others = list(
        queryset.exclude(pk__in=[match.pk for match in favorite_rows])
        .order_by(*ordering)[:remaining]
    )
    return favorite_rows + others


def build_home_digest(*, start, end, day_rows, displayed_ids, favorite_ids):
    """Provide at most 18 simple links around a selected fixture day."""
    excluded = set(displayed_ids)
    preferred = set(favorite_ids)
    # A diverse fallback instead of the first eight rows of an obscure league.
    candidates = [
        row for row in day_rows
        if row.tournament_id not in preferred and row.pk not in excluded
        and (row.status or "").upper() not in (
            "CANC", "CANCELLED", "ABD", "PST", "POSTPONED",
        )
    ]
    def priority(row):
        status = (row.status or "").upper()
        state = 0 if status in ("1H", "2H", "HT", "LIVE", "ET") else (
            1 if status not in FINISHED_CODES else 2
        )
        return (state, row.start_timestamp, row.pk)
    candidates.sort(key=priority)
    chosen = []
    per_competition = {}
    for row in candidates:
        if len(chosen) >= TODAY_LIMIT:
            break
        if per_competition.get(row.tournament_id, 0) >= 2:
            continue
        chosen.append(row.pk)
        per_competition[row.tournament_id] = (
            per_competition.get(row.tournament_id, 0) + 1
        )
    return {
        "other_today": _linked_matches(chosen),
        "recent": _neighbors(start, end, preferred, upcoming=False),
        "upcoming": _neighbors(start, end, preferred, upcoming=True),
    }
