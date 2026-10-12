"""Offline longitudinal product-coverage summaries for BETON/Altenar."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from statistics import mean, median
from typing import Iterable

from .longitudinal import HistoricalSnapshot


@dataclass(frozen=True)
class DailyCoverageRecord:
    local_date: date
    captured_at: datetime
    universe: str
    target_fixtures: int
    safe_matched: int
    coverage_pct: float
    usable_1x2: int
    usable_ou25: int
    usable_btts: int

    @property
    def usable_1x2_pct(self) -> float:
        return _pct(self.usable_1x2, self.target_fixtures)

    @property
    def usable_ou25_pct(self) -> float:
        return _pct(self.usable_ou25, self.target_fixtures)

    @property
    def usable_btts_pct(self) -> float:
        return _pct(self.usable_btts, self.target_fixtures)


def _pct(value: int, denominator: int) -> float:
    return round(
        100.0 * value / denominator,
        2,
    ) if denominator else 0.0


def canonical_daily_snapshots(
    snapshots: Iterable[HistoricalSnapshot],
) -> tuple[HistoricalSnapshot, ...]:
    """Use at most one snapshot per local date.

    The earliest capture is deterministic and avoids weighting a date more
    heavily merely because it happened to be captured multiple times.
    """
    by_date: dict[date, HistoricalSnapshot] = {}

    for snapshot in sorted(
        snapshots,
        key=lambda row: row.captured_at,
    ):
        by_date.setdefault(
            snapshot.local_date,
            snapshot,
        )

    return tuple(
        by_date[target_date]
        for target_date in sorted(by_date)
    )


def build_daily_records(
    *,
    snapshot: HistoricalSnapshot,
    report: dict,
    universe_names: Iterable[str],
) -> list[DailyCoverageRecord]:
    rows: list[DailyCoverageRecord] = []

    for universe_name in universe_names:
        reverse = report["reverse_coverage"][
            universe_name
        ]["safe_resolution"]

        markets = report["market_coverage"][
            universe_name
        ]

        rows.append(
            DailyCoverageRecord(
                local_date=snapshot.local_date,
                captured_at=snapshot.captured_at,
                universe=universe_name,
                target_fixtures=reverse[
                    "target_fixtures"
                ],
                safe_matched=reverse["matched"],
                coverage_pct=reverse[
                    "coverage_pct"
                ],
                usable_1x2=markets[
                    "matched_with_usable_1x2"
                ],
                usable_ou25=markets[
                    "matched_with_usable_ou25"
                ],
                usable_btts=markets[
                    "matched_with_usable_btts"
                ],
            )
        )

    return rows


def aggregate_daily_records(
    records: Iterable[DailyCoverageRecord],
) -> dict[str, dict]:
    grouped: dict[
        str,
        list[DailyCoverageRecord],
    ] = {}

    for record in records:
        grouped.setdefault(
            record.universe,
            [],
        ).append(record)

    result = {}

    for universe, rows in sorted(grouped.items()):
        rows = sorted(
            rows,
            key=lambda row: (
                row.local_date,
                row.captured_at,
            ),
        )

        coverage = [
            row.coverage_pct for row in rows
        ]
        one_x_two = [
            row.usable_1x2_pct for row in rows
        ]
        ou25 = [
            row.usable_ou25_pct for row in rows
        ]
        btts = [
            row.usable_btts_pct for row in rows
        ]

        result[universe] = {
            "days": len(rows),
            "coverage_mean": round(mean(coverage), 2),
            "coverage_median": round(
                median(coverage), 2
            ),
            "coverage_min": min(coverage),
            "coverage_max": max(coverage),
            "usable_1x2_mean_pct": round(
                mean(one_x_two), 2
            ),
            "usable_ou25_mean_pct": round(
                mean(ou25), 2
            ),
            "usable_btts_mean_pct": round(
                mean(btts), 2
            ),
        }

    return result
