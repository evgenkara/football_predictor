"""Receipt-backed LIVE Delta telemetry; no football APIs or production DB."""
import json
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase

from data_collector.services.control_telemetry import _v2_live_delta_row
from web.services.control_telemetry import _validate_v2_delivery


class LiveDeltaReceiptTests(SimpleTestCase):
    def setUp(self):
        self.work = tempfile.TemporaryDirectory()
        self.addCleanup(self.work.cleanup)
        self.root = Path(self.work.name)
        self.now = datetime(2026, 11, 11, 20, 0, tzinfo=timezone.utc)
        self.path = (
            self.root / "artifacts/provider_product_delivery/live_delta_v1.receipt.json"
        )
        self.path.parent.mkdir(parents=True)

    def receipt(self, **changes):
        data = {
            "version": 1, "name": "live_delta",
            "last_success_at": (self.now - timedelta(minutes=2)).isoformat(),
            "received_at": (self.now - timedelta(minutes=2)).isoformat(),
            "schema": 5, "kind": "live_delta_v1",
            "run_id": "e1a738c3-3482-466f-bbf0-9e88c0ff1234",
            "source_sha": "0" * 64, "objects": 3,
        }
        data.update(changes)
        self.path.write_text(json.dumps(data))
        return data

    def test_missing_receipt_is_not_green(self):
        row = _v2_live_delta_row(self.root, now=self.now)
        self.assertEqual(row["status"], "unknown")
        self.assertIsNone(row["last_confirmed_ack_at"])

    def test_verified_receipt_is_green_and_satisfies_site_contract(self):
        receipt = self.receipt()
        row = _v2_live_delta_row(self.root, now=self.now)
        self.assertEqual(row["status"], "ok")
        self.assertEqual(row["last_confirmed_ack_at"], receipt["last_success_at"])
        self.assertEqual(row["objects"], 3)
        self.assertIsNone(row["cursor"])
        _validate_v2_delivery(row, "delivery[1]", set())

    def test_forged_schema_or_kind_is_not_green(self):
        self.receipt(kind="product_snapshot_v1")
        row = _v2_live_delta_row(self.root, now=self.now)
        self.assertEqual(row["status"], "unknown")
        self.assertIsNone(row["last_confirmed_ack_at"])

    def test_stale_ack_does_not_look_fresh(self):
        old = (self.now - timedelta(hours=7)).isoformat()
        self.receipt(last_success_at=old, received_at=old)
        row = _v2_live_delta_row(self.root, now=self.now)
        self.assertEqual(row["status"], "stale")

    def test_site_rejects_mislabelled_live_delta_ack(self):
        self.receipt()
        row = _v2_live_delta_row(self.root, now=self.now)
        row["kind"] = "product_snapshot_v1"
        with self.assertRaises(ValidationError):
            _validate_v2_delivery(row, "delivery[1]", set())
