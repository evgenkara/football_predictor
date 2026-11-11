"""Short-lived, user-independent cache for Magicscore's fixture day index.

Only stores primitive database columns, never HTML, user favourites, PRO
entitlements, predictions, sponsor placements or LIVE payloads. Shared cache
backends can be used; LocMem is still useful per Gunicorn process.
"""
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone


INDEX_FIELDS = (
    "pk", "tournament_id", "home_team_id", "away_team_id",
    "start_timestamp", "status", "home_score", "away_score",
)


def _read_index_rows(queryset):
    return list(
        queryset.order_by("start_timestamp", "tournament__name")
        .values_list(*INDEX_FIELDS)
    )


def fixture_day_index_rows(queryset, *, start, end, live_only=False, tournament_id=None):
    """Return only shared fixture index values with bounded staleness.

    A cache miss still costs one DB query; this is NOT DDoS protection.
    A shared full-day index and each tournament-filtered index must have
    DIFFERENT keys. Never reuse a cached full-day subset for another league.
    Page, user and language do not affect the primitive cached fixture rows.
    No whole-page caching: LIVE, favourites and paid entitlements stay fresh.
    """
    if live_only or not getattr(settings, "MAGICSCORE_HOME_INDEX_CACHE_ENABLED", False):
        return _read_index_rows(queryset)

    scope = "all" if tournament_id is None else f"t:{int(tournament_id)}"
    key = f"ms:home:index:v2:{scope}:{int(start.timestamp())}:{int(end.timestamp())}"
    try:
        cached = cache.get(key)
        if cached is not None:
            return cached
    except Exception:
        # A broken shared cache must never take the public calendar down.
        return _read_index_rows(queryset)

    now = timezone.now()
    if start <= now + timedelta(days=1) and end >= now - timedelta(days=1):
        ttl_seconds = 5
    elif end < now - timedelta(days=2):
        ttl_seconds = 120
    else:
        ttl_seconds = 30

    rows = _read_index_rows(queryset)
    try:
        cache.set(key, rows, timeout=ttl_seconds)
    except Exception:
        pass
    return rows
