"""Read-only selection of canonical match statistics for presentation."""

from django.db.models import Case, IntegerField, Value, When
from django.shortcuts import get_object_or_404

from football.models import ExternalProvider, Match, MatchStatistics


STATISTICS_PROVIDER_PRIORITY = (
    ExternalProvider.API_FOOTBALL,
    ExternalProvider.SOFASCORE,
)


def get_match_statistics(match_id):
    """Return the canonical match and its highest-priority normalized row."""
    match = get_object_or_404(Match.objects.only("id"), pk=match_id)
    priority = Case(
        *(
            When(provider=provider, then=Value(index))
            for index, provider in enumerate(STATISTICS_PROVIDER_PRIORITY)
        ),
        output_field=IntegerField(),
    )
    statistics = (
        MatchStatistics.objects.filter(
            match_id=match.id,
            provider__in=STATISTICS_PROVIDER_PRIORITY,
        )
        .annotate(_provider_priority=priority)
        .order_by("_provider_priority")
        .first()
    )
    return match, statistics
