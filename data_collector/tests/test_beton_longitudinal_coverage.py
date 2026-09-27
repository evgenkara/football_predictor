from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path

from django.test import SimpleTestCase

from data_collector.beton_altenar.longitudinal import (
    HistoricalSnapshot,
)
from data_collector.beton_altenar.longitudinal_coverage import (
    DailyCoverageRecord,
    aggregate_daily_records,
    build_daily_records,
    canonical_daily_snapshots,
)


def snapshot(day, hour, sha):
    return HistoricalSnapshot(
        payload_path=Path("payload.json"),
        metadata_path=Path("payload.meta.json"),
        captured_at=datetime(
            day.year,
            day.month,
            day.day,
            hour,
            tzinfo=timezone.utc,
        ),
        local_date=day,
        scope="today",
        culture="en-GB",
        sha256=sha,
        event_count=1,
        market_count=1,
        odd_count=1,
        payload={},
    )


class BetonLongitudinalCoverageTests(
    SimpleTestCase
):
    def test_one_snapshot_per_date_uses_earliest(self):
        day = date(2026, 9, 27)

        later = snapshot(
            day,
            12,
            "b" * 64,
        )
        earlier = snapshot(
            day,
            9,
            "a" * 64,
        )

        selected = canonical_daily_snapshots([
            later,
            earlier,
        ])

        self.assertEqual(len(selected), 1)
        self.assertEqual(
            selected[0].sha256,
            "a" * 64,
        )

    def test_different_dates_are_preserved(self):
        rows = canonical_daily_snapshots([
            snapshot(
                date(2026, 9, 28),
                10,
                "b" * 64,
            ),
            snapshot(
                date(2026, 9, 27),
                10,
                "a" * 64,
            ),
        ])

        self.assertEqual(len(rows), 2)
        self.assertEqual(
            rows[0].local_date,
            date(2026, 9, 27),
        )

    def test_build_daily_records(self):
        snap = snapshot(
            date(2026, 9, 27),
            10,
            "a" * 64,
        )

        report = {
            "reverse_coverage": {
                "CORE": {
                    "safe_resolution": {
                        "target_fixtures": 100,
                        "matched": 40,
                        "coverage_pct": 40.0,
                    }
                }
            },
            "market_coverage": {
                "CORE": {
                    "matched_with_usable_1x2": 40,
                    "matched_with_usable_ou25": 30,
                    "matched_with_usable_btts": 20,
                }
            },
        }

        rows = build_daily_records(
            snapshot=snap,
            report=report,
            universe_names=["CORE"],
        )

        self.assertEqual(len(rows), 1)
        self.assertEqual(
            rows[0].safe_matched,
            40,
        )
        self.assertEqual(
            rows[0].usable_ou25_pct,
            30.0,
        )

    def test_market_percentages_use_target_denominator(self):
        row = DailyCoverageRecord(
            local_date=date(2026, 9, 27),
            captured_at=datetime(
                2026,
                9,
                27,
                10,
                tzinfo=timezone.utc,
            ),
            universe="CORE",
            target_fixtures=20,
            safe_matched=10,
            coverage_pct=50.0,
            usable_1x2=10,
            usable_ou25=8,
            usable_btts=5,
        )

        self.assertEqual(
            row.usable_1x2_pct,
            50.0,
        )
        self.assertEqual(
            row.usable_ou25_pct,
            40.0,
        )
        self.assertEqual(
            row.usable_btts_pct,
            25.0,
        )

    def test_aggregate_mean_median_min_max(self):
        records = [
            DailyCoverageRecord(
                local_date=date(2026, 9, 27),
                captured_at=datetime(
                    2026,
                    9,
                    27,
                    10,
                    tzinfo=timezone.utc,
                ),
                universe="CORE",
                target_fixtures=100,
                safe_matched=20,
                coverage_pct=20.0,
                usable_1x2=20,
                usable_ou25=10,
                usable_btts=5,
            ),
            DailyCoverageRecord(
                local_date=date(2026, 9, 28),
                captured_at=datetime(
                    2026,
                    9,
                    28,
                    10,
                    tzinfo=timezone.utc,
                ),
                universe="CORE",
                target_fixtures=100,
                safe_matched=40,
                coverage_pct=40.0,
                usable_1x2=40,
                usable_ou25=20,
                usable_btts=10,
            ),
        ]

        summary = aggregate_daily_records(
            records
        )["CORE"]

        self.assertEqual(
            summary["days"],
            2,
        )
        self.assertEqual(
            summary["coverage_mean"],
            30.0,
        )
        self.assertEqual(
            summary["coverage_median"],
            30.0,
        )
        self.assertEqual(
            summary["coverage_min"],
            20.0,
        )
        self.assertEqual(
            summary["coverage_max"],
            40.0,
        )
