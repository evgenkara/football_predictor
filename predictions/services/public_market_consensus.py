"""Read-only bookmaker consensus from verified canonical odds, never model output.

Products receive only bounded normalized FT quotes; immutable provider RAW
remains on the collector. Do not combine selections from different snapshots.
"""
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal
from math import isfinite
from statistics import median

from django.db.models import Q
from django.utils import timezone

from predictions.models import CanonicalOddsQuote


PUBLIC_PROVIDERS = frozenset({
    "api_football", "beton_altenar", "propline", "the_odds_api",
})
MAX_QUOTE_AGE = timedelta(hours=48)
MAX_ROWS_PER_MATCH = 5000
MIN_BOOKMAKERS = 2
MARKETS = {
    "1X2": ("RESULT_1X2", None, ("HOME", "DRAW", "AWAY")),
    "BTTS": ("BTTS", None, ("YES", "NO")),
    "OU25": ("TOTALS", Decimal("2.5"), ("OVER", "UNDER")),
}


def _snapshot_group_rows(rows, market_code, selections, *, now, kickoff):
    """Latest single-source snapshot per independently identified bookmaker."""
    groups = defaultdict(list)
    for q in rows:
        if (q.provider not in PUBLIC_PROVIDERS or
                not q.source_snapshot_key or not q.bookmaker or
                q.captured_at is None or timezone.is_naive(q.captured_at) or
                not now - MAX_QUOTE_AGE <= q.captured_at <= now or
                not q.captured_at < kickoff or
                (q.source_updated_at is not None and
                 (timezone.is_naive(q.source_updated_at) or
                  q.source_updated_at > now or q.source_updated_at >= kickoff))):
            continue
        selection = q.selection
        if selection not in selections:
            continue
        odd = float(q.decimal_odds)
        if not isfinite(odd) or odd <= 1:
            continue
        source = (q.provider, q.bookmaker)
        # The canonical market family already isolates 1X2/BTTS/OU2.5.
        # Group all selections of one source/event/receipt; never split one
        # verified market because provider-native per-side IDs differ.
        snapshot = (q.source_snapshot_key, q.source_event_id)
        groups[(source, snapshot)].append(q)
    latest = {}
    for (source, snapshot), bucket in groups.items():
        # Explicitly choose the latest whole source/bookmaker snapshot before
        # deciding completeness. Never cherry-pick a convenient older triple.
        key = (max(q.captured_at for q in bucket), str(snapshot))
        if source not in latest or key > latest[source][0]:
            latest[source] = (key, bucket)

    vectors, sources, timepoints = [], set(), []
    for (provider, bookmaker), (_, bucket) in latest.items():
        # A complete selection set is required in this SAME snapshot/market.
        if len(bucket) != len(selections) or set(q.selection for q in bucket) != set(selections):
            continue
        odds = {q.selection: float(q.decimal_odds) for q in bucket}
        implied = [1.0 / odds[key] for key in selections]
        total = sum(implied)
        if not isfinite(total) or total <= 0:
            continue
        vectors.append([v / total for v in implied])
        sources.add(provider)
        timepoints.append(max(q.captured_at for q in bucket))
    if len(vectors) < MIN_BOOKMAKERS:
        return None
    values = [median(v[i] for v in vectors) for i in range(len(selections))]
    norm = sum(values)
    return {
        "probabilities": dict(zip(selections, (v / norm for v in values))),
        "bookmaker_count": len(vectors),
        "source": "MARKET_CONSENSUS",
        "providers": sorted(sources),
        "captured_at": max(timepoints).isoformat(),
    }


def public_market_consensus(match, *, as_of=None):
    """One bounded DB read; independent bookmaker probabilities only."""
    now = as_of or timezone.now()
    kickoff = match.start_timestamp
    if (kickoff is None or now is None or timezone.is_naive(now) or
            timezone.is_naive(kickoff) or now >= kickoff):
        return {}
    qs = (
        CanonicalOddsQuote.objects.filter(
            match_id=match.pk,
            provider__in=PUBLIC_PROVIDERS,
            period="FULL_TIME",
            team_scope="NONE",
            captured_at__lte=now,
            captured_at__gte=now - MAX_QUOTE_AGE,
            captured_at__lt=kickoff,
            source_snapshot_key__isnull=False,
        )
        .exclude(source_snapshot_key="")
        .filter(
            Q(market_family__in=("RESULT_1X2", "BTTS"), line__isnull=True)
            | Q(market_family="TOTALS", line=Decimal("2.5"))
        )
        .order_by("-captured_at", "-pk")
    )
    rows = list(qs[: MAX_ROWS_PER_MATCH + 1])
    if len(rows) > MAX_ROWS_PER_MATCH:
        return {}  # Fail closed; no implicit truncation/cherry picking.
    results = {}
    for code, (family, line, choices) in MARKETS.items():
        subset = [q for q in rows if q.market_family == family and
                  (line is None or q.line == line)]
        market = _snapshot_group_rows(subset, code, choices, now=now, kickoff=kickoff)
        if market:
            results[code] = market
    return results
