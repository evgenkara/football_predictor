"""Product publication policy for historical match archive observations.

This is an export-only rule. The collector keeps its complete immutable
receipt/index history, including very old fixtures used by Model Arena.
The public VPS receives detailed match entities only for the two most
recent *active* seasons of each canonical tournament. Player career,
transfers, standings and other reference records are never filtered here.

No HTTP, no fuzzy identity, no changes to stored source observations.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import timedelta

from django.db.models import Max, Min
from django.utils import timezone


PUBLIC_MATCH_KINDS = frozenset({
    "match", "match_event", "match_statistics",
    "match_lineups", "match_players",
})

# Upcoming fixtures near a season turnover should belong to the new current
# season even before kickoff. Do not advance to a distant future calendar.
FUTURE_START_WINDOW = timedelta(days=45)
# Competitions that ceased years ago have no current public season.
ACTIVE_TOURNAMENT_WINDOW = timedelta(days=550)


def eligible_native_matches(observations, *, now=None):
    """Return only verified provider/fixture pairs within current + last season.

    A canonical Match is required: unidentified provider observations stay in
    the local archive and may be reprojected if an identity becomes verified.
    Tournament seasons are ordered by their actual fixture starts, NOT by
    season primary keys or string labels (2026, 2026/27, 2026/2027).
    """
    from football.models import Match
    from provider_data.models import ProviderMatchLink

    now = now or timezone.now()
    native_pairs = {
        (obs.provider_id, obs.external_id)
        for obs in observations if obs.entity_type in PUBLIC_MATCH_KINDS
    }
    if not native_pairs:
        return set()

    providers = {provider for provider, _ in native_pairs}
    native_ids = {native_id for _, native_id in native_pairs}
    verified = {}
    for provider_id, native_id, match_id in (
        ProviderMatchLink.objects.filter(
            provider_id__in=providers,
            external_match_id__in=native_ids,
            is_verified=True, is_safe=True,
        ).values_list("provider_id", "external_match_id", "match_id")
    ):
        key = (provider_id, native_id)
        if key in native_pairs:
            verified[key] = match_id
    if not verified:
        return set()

    matches = {
        row["id"]: row
        for row in Match.objects.filter(pk__in=verified.values()).values(
            "id", "tournament_id", "season_id",
        )
    }
    tournaments = {item["tournament_id"] for item in matches.values()}
    if not tournaments:
        return set()

    grouped = defaultdict(list)
    for row in (
        Match.objects.filter(
            tournament_id__in=tournaments,
            start_timestamp__lte=now + FUTURE_START_WINDOW,
        )
        .values("tournament_id", "season_id")
        .annotate(first=Min("start_timestamp"), last=Max("start_timestamp"))
    ):
        if row["season_id"] and row["first"]:
            grouped[row["tournament_id"]].append(row)

    published_seasons = {}
    for tournament_id, candidates in grouped.items():
        candidates.sort(key=lambda r: (r["first"], r["last"]), reverse=True)
        # No active/current season means there is no old match detail to
        # publish for a defunct competition.
        if (candidates and candidates[0]["last"]
                >= now - ACTIVE_TOURNAMENT_WINDOW):
            published_seasons[tournament_id] = {
                row["season_id"] for row in candidates[:2]
            }

    return {
        key for key, match_id in verified.items()
        if (match_id in matches
            and matches[match_id]["season_id"] in published_seasons.get(
                matches[match_id]["tournament_id"], set()
            ))
    }
