"""Deterministic point-in-time queries over immutable BETON history."""

from __future__ import annotations

from datetime import date, datetime
from typing import Iterable

from .longitudinal import HistoricalSnapshot


def snapshots_known_at(
    snapshots: Iterable[HistoricalSnapshot],
    *,
    as_of: datetime,
    target_date: date | None = None,
    scope: str | None = None,
) -> tuple[HistoricalSnapshot, ...]:
    if as_of.tzinfo is None:
        raise ValueError("as_of must be timezone-aware")
    return tuple(sorted(
        (
            row for row in snapshots
            if row.captured_at <= as_of
            and (target_date is None or row.local_date == target_date)
            and (scope is None or row.scope == scope)
        ),
        key=lambda row: (row.captured_at, row.sha256),
    ))


def latest_snapshot_known_at(
    snapshots: Iterable[HistoricalSnapshot],
    *,
    as_of: datetime,
    target_date: date,
    scope: str | None = None,
) -> HistoricalSnapshot | None:
    eligible = snapshots_known_at(
        snapshots, as_of=as_of, target_date=target_date, scope=scope,
    )
    return eligible[-1] if eligible else None
