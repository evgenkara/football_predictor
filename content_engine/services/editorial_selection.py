"""Read-only, quota-free editorial tournament resolution and match shortlist."""

from django.conf import settings
from django.core.exceptions import ValidationError

from content_engine.editorial_policy import (
    TIER_PRIORITY, curated_tier, parse_extra_tiers,
)
from content_engine.opportunities.selector import select_content_opportunities
from football.models import Match, Tournament


def approved_tournament_priorities():
    """Resolve curated tournament identities to canonical DB IDs, fail closed."""
    raw = getattr(settings, "CONTENT_EDITORIAL_TOURNAMENT_EXTRA_IDS", "")
    try:
        explicit = parse_extra_tiers(raw)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc
    tournaments = list(Tournament.objects.only("id", "name", "country_code"))
    known_ids = {t.pk for t in tournaments}
    missing = set(explicit) - known_ids
    if missing:
        raise ValidationError(
            "Editorial overrides contain unknown canonical tournament IDs."
        )
    selected = {}
    for tournament in tournaments:
        tier = explicit.get(tournament.pk) or curated_tier(
            tournament.name, tournament.country_code
        )
        if tier is not None:
            selected[tournament.pk] = TIER_PRIORITY[tier]
    return selected


def select_editorial_opportunities(*, start_at, end_at, now, limit=40,
                                   content_types=None):
    """Rank only approved tournament matches; no external HTTP or writes."""
    priorities = approved_tournament_priorities()
    if not priorities:
        return ()
    kwargs = {
        "start_at": start_at,
        "end_at": end_at,
        "now": now,
        "limit": limit,
        "match_queryset": Match.objects.filter(tournament_id__in=priorities),
        "competition_priorities": priorities,
    }
    if content_types is not None:
        kwargs["content_types"] = content_types
    return select_content_opportunities(**kwargs)
