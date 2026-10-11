"""Prediction Engine vNext: strict full-time market consensus."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import isfinite
from statistics import median


MARKETS = {
    "1X2": (None, ("H", "D", "A")),
    "OU25": ("2.5", ("OVER", "UNDER")),
    "BTTS": (None, ("YES", "NO")),
}


@dataclass(frozen=True)
class Quote:
    match_id: int
    source: str
    bookmaker_id: str
    snapshot_id: str
    market: str
    period: str
    line: str | None
    outcome: str
    odd: float
    available_at: datetime
    identity_verified: bool = False


@dataclass(frozen=True)
class Consensus:
    match_id: int
    market: str
    bookmaker_count: int
    probabilities: tuple[tuple[str, float], ...]


def consensus(
    quotes,
    *,
    match_id: int,
    market: str,
    as_of: datetime,
    max_age: timedelta = timedelta(hours=48),
    min_books: int = 2,
):
    """
    Strict full-time bookmaker consensus.

    identity_verified=True is allowed only after
    provider-specific RAW market identity validation.

    available_at must be the causal availability time
    of the underlying source quote.
    """

    if market not in MARKETS:
        raise ValueError(f"Unsupported market: {market}")

    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("as_of must be timezone-aware")

    if max_age <= timedelta(0) or min_books < 1:
        raise ValueError("Invalid consensus parameters")

    line, sides = MARKETS[market]

    by_snapshot = defaultdict(list)

    for q in quotes:
        if (
            q.match_id != match_id
            or q.market != market
            or q.period != "FT"
            or q.line != line
            or q.outcome not in sides
            or not q.identity_verified
            or not q.source
            or not q.bookmaker_id
            or not q.snapshot_id
            or not isfinite(q.odd)
            or q.odd <= 1
            or q.available_at.tzinfo is None
            or q.available_at.utcoffset() is None
            or not (
                timedelta(0)
                <= as_of - q.available_at
                <= max_age
            )
        ):
            continue

        key = (
            q.source,
            q.bookmaker_id,
            q.snapshot_id,
        )
        by_snapshot[key].append(q)

    # Select latest snapshot per source/bookmaker.
    # Never combine outcomes across snapshots.

    latest = {}

    for (source, bookmaker, sid), rows in by_snapshot.items():
        stamp = max(q.available_at for q in rows)
        identity = (source, bookmaker)

        if (
            identity not in latest
            or (stamp, sid) > latest[identity][0]
        ):
            latest[identity] = (
                (stamp, sid),
                rows,
            )

    per_book = []

    for _, rows in latest.values():

        # Reject partial or duplicated outcomes.
        if (
            len(rows) != len(sides)
            or {q.outcome for q in rows} != set(sides)
        ):
            continue

        odds = {
            q.outcome: q.odd
            for q in rows
        }

        implied = [
            1.0 / odds[side]
            for side in sides
        ]

        total = sum(implied)

        per_book.append([
            p / total
            for p in implied
        ])

    if len(per_book) < min_books:
        return None

    # Aggregate probabilities, not unrelated odds.
    values = [
        median(book[i] for book in per_book)
        for i in range(len(sides))
    ]

    norm = sum(values)

    return Consensus(
        match_id=match_id,
        market=market,
        bookmaker_count=len(per_book),
        probabilities=tuple(
            (side, value / norm)
            for side, value in zip(sides, values)
        ),
    )
