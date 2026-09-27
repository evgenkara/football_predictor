from __future__ import annotations

import json
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from django.test import SimpleTestCase

from data_collector.beton_altenar.longitudinal import (
    discover_snapshots,
    duplicate_groups,
    history_summary,
)
from data_collector.beton_altenar.snapshot_store import BetonSnapshotStore


class BetonLongitudinalTests(SimpleTestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.root = Path(self.tempdir.name)
        self.store = BetonSnapshotStore(self.root)

    def _save(
        self,
        *,
        captured_at: datetime,
        local_date: date,
        payload=None,
        scope="today",
    ):
        payload = payload or {
            "events": [{"id": 1}],
            "markets": [{"id": 2}],
            "odds": [{"id": 3}],
        }

        return self.store.store(
            payload,
            captured_at=captured_at,
            local_date=local_date,
            scope=scope,
            culture="en-GB",
            timezone_name="Europe/Kyiv",
            http_status=200,
            request_params={
                "culture": "en-GB",
                "sportId": 66,
            },
            endpoint_type=scope,
        )

    def test_empty_history(self):
        snapshots = discover_snapshots(self.root)

        self.assertEqual(snapshots, ())
        self.assertEqual(
            history_summary(snapshots),
            {
                "snapshots": 0,
                "distinct_dates": 0,
                "distinct_payloads": 0,
                "events_observed": 0,
                "markets_observed": 0,
                "odds_observed": 0,
            },
        )

    def test_discovers_and_verifies_snapshot(self):
        self._save(
            captured_at=datetime(
                2026, 9, 27, 10, 0, tzinfo=timezone.utc
            ),
            local_date=date(2026, 9, 27),
        )

        snapshots = discover_snapshots(self.root)

        self.assertEqual(len(snapshots), 1)
        self.assertEqual(snapshots[0].culture, "en-GB")
        self.assertEqual(
            snapshots[0].local_date,
            date(2026, 9, 27),
        )

    def test_snapshots_are_sorted_by_capture_time(self):
        later = datetime(
            2026, 9, 28, 12, 0, tzinfo=timezone.utc
        )
        earlier = datetime(
            2026, 9, 27, 12, 0, tzinfo=timezone.utc
        )

        self._save(
            captured_at=later,
            local_date=date(2026, 9, 28),
        )
        self._save(
            captured_at=earlier,
            local_date=date(2026, 9, 27),
        )

        snapshots = discover_snapshots(self.root)

        self.assertEqual(
            snapshots[0].local_date,
            date(2026, 9, 27),
        )
        self.assertEqual(
            snapshots[1].local_date,
            date(2026, 9, 28),
        )

    def test_duplicate_payload_is_detected(self):
        payload = {
            "events": [{"id": 10}],
            "markets": [],
            "odds": [],
        }

        self._save(
            captured_at=datetime(
                2026, 9, 27, 10, 0, tzinfo=timezone.utc
            ),
            local_date=date(2026, 9, 27),
            payload=payload,
        )

        self._save(
            captured_at=datetime(
                2026, 9, 28, 10, 0, tzinfo=timezone.utc
            ),
            local_date=date(2026, 9, 28),
            payload=payload,
        )

        snapshots = discover_snapshots(self.root)
        duplicates = duplicate_groups(snapshots)

        self.assertEqual(len(duplicates), 1)
        group = next(iter(duplicates.values()))
        self.assertEqual(len(group), 2)

    def test_tampered_payload_is_rejected(self):
        snapshot = self._save(
            captured_at=datetime(
                2026, 9, 27, 10, 0, tzinfo=timezone.utc
            ),
            local_date=date(2026, 9, 27),
        )

        snapshot.payload_path.write_text(
            json.dumps({"events": [{"id": 999}]}),
            encoding="utf-8",
        )

        with self.assertRaises(ValueError):
            discover_snapshots(self.root)

    def test_summary_counts_dates_and_payloads(self):
        first = datetime(
            2026, 9, 27, 9, 0, tzinfo=timezone.utc
        )

        self._save(
            captured_at=first,
            local_date=date(2026, 9, 27),
            payload={
                "events": [{"id": 1}, {"id": 2}],
                "markets": [{"id": 3}],
                "odds": [{"id": 4}, {"id": 5}],
            },
        )

        self._save(
            captured_at=first + timedelta(days=1),
            local_date=date(2026, 9, 28),
            payload={
                "events": [{"id": 6}],
                "markets": [{"id": 7}, {"id": 8}],
                "odds": [{"id": 9}],
            },
        )

        summary = history_summary(
            discover_snapshots(self.root)
        )

        self.assertEqual(summary["snapshots"], 2)
        self.assertEqual(summary["distinct_dates"], 2)
        self.assertEqual(summary["distinct_payloads"], 2)
        self.assertEqual(summary["events_observed"], 3)
        self.assertEqual(summary["markets_observed"], 3)
        self.assertEqual(summary["odds_observed"], 3)
