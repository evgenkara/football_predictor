"""Central validation and no-vig probability normalization."""

from __future__ import annotations

import math
from collections import Counter

from .domain import CanonicalMarket, CanonicalQuote, QuoteStatus, quote_with_probabilities
from .taxonomy import spec_for


class MarketNormalizationError(ValueError):
    pass


def normalize_market(quotes: list[CanonicalQuote] | tuple[CanonicalQuote, ...]) -> CanonicalMarket:
    if not quotes:
        raise MarketNormalizationError("market has no quotes")
    first = quotes[0]
    identity = (
        first.fixture_id,
        first.market,
        first.line,
        first.provider,
        first.bookmaker,
        first.captured_at,
        first.kickoff_at,
    )
    if any(
        (
            q.fixture_id,
            q.market,
            q.line,
            q.provider,
            q.bookmaker,
            q.captured_at,
            q.kickoff_at,
        ) != identity
        for q in quotes
    ):
        raise MarketNormalizationError("quotes do not describe one market snapshot")

    spec = spec_for(first.market)
    if spec.line_required and first.line is None:
        raise MarketNormalizationError("market line is required")
    if not spec.line_required and first.line is not None:
        raise MarketNormalizationError("market line must be null")
    if spec.fixed_line is not None and first.line != spec.fixed_line:
        raise MarketNormalizationError("total line does not match canonical market ID")

    counts = Counter(q.selection for q in quotes)
    unique = set(counts)
    valid = (
        all(count == 1 for count in counts.values())
        and unique.issubset(spec.selections)
        and all(q.status is not QuoteStatus.SUSPENDED for q in quotes)
        and first.captured_at < first.kickoff_at
    )
    complete = valid and unique == set(spec.selections)
    implied = {q.selection: 1.0 / q.decimal_odds for q in quotes}
    if not all(math.isfinite(value) and 0.0 < value < 1.0 for value in implied.values()):
        raise MarketNormalizationError("non-finite implied probability")

    overround = None
    normalized: dict = {}
    if complete and spec.mutually_exclusive:
        overround = sum(implied.values())
        if not math.isfinite(overround) or overround <= 0.0:
            raise MarketNormalizationError("invalid market overround")
        normalized = {selection: value / overround for selection, value in implied.items()}
        if not math.isclose(sum(normalized.values()), 1.0, rel_tol=0.0, abs_tol=1e-9):
            raise MarketNormalizationError("no-vig probabilities do not sum to one")

    enriched = tuple(
        quote_with_probabilities(
            q,
            implied=implied[q.selection],
            no_vig=normalized.get(q.selection),
        )
        for q in sorted(quotes, key=lambda item: item.selection.value)
    )
    return CanonicalMarket(
        fixture_id=first.fixture_id,
        market=first.market,
        line=first.line,
        provider=first.provider,
        bookmaker=first.bookmaker,
        captured_at=first.captured_at,
        kickoff_at=first.kickoff_at,
        quotes=enriched,
        complete=complete,
        valid=valid,
        overround=overround,
    )
