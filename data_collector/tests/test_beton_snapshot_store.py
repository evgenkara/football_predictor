from __future__ import annotations

import hashlib
import json
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path

from django.test import SimpleTestCase

from data_collector.beton_altenar.snapshot_store import BetonSnapshotStore


class BetonSnapshotStoreTests(SimpleTestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.root = Path(self.tempdir.name)
        self.store = BetonSnapshotStore(self.root)

        self.payload = {
            "events": [{"id": 1001, "startDate": "2026-09-27T12:30:45.123456Z"}],
            "markets": [{"id": 2001}, {"id": 2002}],
            "odds": [{"id": 3001}, {"id": 3002}, {"id": 3003}],
        }

        self.captured_at = datetime(
            2026, 9, 27, 10, 30, 45, 123456,
            tzinfo=timezone.utc,
        )

    def _store(self):
        return self.store.store(
            self.payload,
            captured_at=self.captured_at,
            local_date=date(2026, 9, 27),
            scope="today",
            culture="en-GB",
            timezone_name="Europe/Kyiv",
            http_status=200,
            request_params={
                "culture": "en-GB",
                "couponType": 1,
                "sportId": 66,
            },
            endpoint_type="today",
        )

    def test_stores_payload_and_metadata(self):
        snapshot = self._store()

        self.assertTrue(snapshot.payload_path.exists())
        self.assertTrue(snapshot.metadata_path.exists())

        payload = json.loads(
            snapshot.payload_path.read_text(encoding="utf-8")
        )
        metadata = json.loads(
            snapshot.metadata_path.read_text(encoding="utf-8")
        )

        self.assertEqual(payload, self.payload)
        self.assertEqual(metadata["source"], "beton")
        self.assertEqual(metadata["provider"], "altenar")
        self.assertEqual(metadata["culture"], "en-GB")
        self.assertEqual(metadata["scope"], "today")
        self.assertEqual(metadata["event_count"], 1)
        self.assertEqual(metadata["market_count"], 2)
        self.assertEqual(metadata["odd_count"], 3)
        self.assertEqual(metadata["event_timing"], [{
            "event_id": "1001",
            "kickoff": "2026-09-27T12:30:45.123456Z",
            "seconds_to_kickoff": 7200,
        }])

    def test_sha256_matches_exact_stored_payload(self):
        snapshot = self._store()

        expected = hashlib.sha256(
            snapshot.payload_path.read_bytes()
        ).hexdigest()

        self.assertEqual(snapshot.sha256, expected)
        self.assertTrue(self.store.verify(snapshot))

    def test_snapshot_path_is_date_partitioned(self):
        snapshot = self._store()

        self.assertEqual(snapshot.payload_path.parent.name, "09")
        self.assertEqual(snapshot.payload_path.parent.parent.name, "2026")
        self.assertTrue(snapshot.payload_path.name.endswith("_today.json"))

    def test_existing_snapshot_is_never_overwritten(self):
        first = self._store()
        original = first.payload_path.read_bytes()

        with self.assertRaises(FileExistsError):
            self._store()

        self.assertEqual(first.payload_path.read_bytes(), original)

    def test_naive_capture_timestamp_is_rejected(self):
        with self.assertRaises(ValueError):
            self.store.store(
                self.payload,
                captured_at=datetime(2026, 9, 27, 10, 30),
                local_date=date(2026, 9, 27),
                scope="today",
                culture="en-GB",
                timezone_name="Europe/Kyiv",
                http_status=200,
                request_params={},
                endpoint_type="today",
            )

    def test_unsafe_scope_is_rejected(self):
        with self.assertRaises(ValueError):
            self.store.store(
                self.payload,
                captured_at=self.captured_at,
                local_date=date(2026, 9, 27),
                scope="../today",
                culture="en-GB",
                timezone_name="Europe/Kyiv",
                http_status=200,
                request_params={},
                endpoint_type="today",
            )
