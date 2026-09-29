"""Provider-independent odds foundation.

The package is intentionally pure except for :mod:`repository`, which is the
Django boundary.  Importing this package never imports Django models.
"""

from .context import get_odds_context
from .domain import (
    CanonicalMarket,
    CanonicalQuote,
    Cutoff,
    IdentityClass,
    IdentityResolution,
    MarketId,
    OddsContext,
    QuoteStatus,
    ResolutionStatus,
    SelectionId,
)

__all__ = [
    "CanonicalMarket",
    "CanonicalQuote",
    "Cutoff",
    "IdentityClass",
    "IdentityResolution",
    "MarketId",
    "OddsContext",
    "QuoteStatus",
    "ResolutionStatus",
    "SelectionId",
    "get_odds_context",
]
