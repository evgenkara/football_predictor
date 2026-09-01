"""Read-only canonical match queries and public status normalization."""

from datetime import datetime, time, timedelta, timezone

from django.db.models import Q
from django.shortcuts import get_object_or_404

from football.models import Match


PUBLIC_MATCH_STATUSES = (
    "scheduled",
    "live",
    "finished",
    "postponed",
    "cancelled",
    "interrupted",
    "suspended",
    "abandoned",
    "awarded",
    "walkover",
    "unknown",
)

# Keys are normalized with strip/lower. These aliases cover canonical values,
# API-Football short codes, and historical provider-neutral SofaScore values.
_STATUS_ALIASES = {
    "scheduled": {"scheduled", "notstarted", "not_started", "not started", "ns", "tbd"},
    "live": {
        "live",
        "inprogress",
        "in_progress",
        "in progress",
        "1h",
        "ht",
        "2h",
        "et",
        "bt",
        "p",
    },
    "finished": {"finished", "ft", "aet", "pen", "afterextra", "afterpenalties"},
    "postponed": {"postponed", "pst"},
    "cancelled": {"cancelled", "canceled", "canc"},
    "interrupted": {"interrupted", "int"},
    "suspended": {"suspended", "susp"},
    "abandoned": {"abandoned", "abd"},
    "awarded": {"awarded", "awd"},
    "walkover": {"walkover", "wo"},
}


def normalize_public_status(stored_status):
    normalized = (stored_status or "").strip().lower()
    for public_status, aliases in _STATUS_ALIASES.items():
        if normalized in aliases:
            return public_status
    return "unknown"


def _status_query(public_status):
    known_aliases = {alias for aliases in _STATUS_ALIASES.values() for alias in aliases}

    if public_status == "unknown":
        query = Q()
        for alias in known_aliases:
            query &= ~Q(status__iexact=alias)
        return query

    query = Q()
    for alias in _STATUS_ALIASES[public_status]:
        query |= Q(status__iexact=alias)
    return query


def list_matches(*, date=None, tournament_id=None, team_id=None, status=None):
    queryset = Match.objects.select_related(
        "home_team",
        "away_team",
        "tournament",
        "season",
    )

    if date is not None:
        day_start = datetime.combine(date, time.min, tzinfo=timezone.utc)
        queryset = queryset.filter(
            start_timestamp__gte=day_start,
            start_timestamp__lt=day_start + timedelta(days=1),
        )
    if tournament_id is not None:
        queryset = queryset.filter(tournament_id=tournament_id)
    if team_id is not None:
        queryset = queryset.filter(Q(home_team_id=team_id) | Q(away_team_id=team_id))
    if status is not None:
        queryset = queryset.filter(_status_query(status))

    return queryset.order_by("start_timestamp", "id")


def get_match(match_id):
    return get_object_or_404(list_matches(), pk=match_id)
