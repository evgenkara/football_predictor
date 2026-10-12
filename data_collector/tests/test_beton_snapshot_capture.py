from __future__ import annotations

import json
import tempfile
from datetime import date
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from django.core.management import call_command
from django.test import SimpleTestCase

from data_collector.beton_altenar.types import FetchResult
from data_collector.beton_altenar.client import BetonClientError


def fake_api_context(**kwargs):
    captured = kwargs["manifest_captured_at"].isoformat()
    return {
        "schema_version": "beton_api_context_v1",
        "created_at": captured,
        "manifest_captured_at": captured,
        "beton_snapshot_captured_at": None,
        "capture_delta_seconds": None,
        "beton_snapshot_sha256": None,
        "beton_snapshot_filename": None,
        "local_date": kwargs["local_date"].isoformat(),
        "scope": kwargs["scope"],
        "culture": kwargs["culture"],
        "timezone": kwargs["timezone_name"],
        "fixture_count": 0,
        "fixtures": [],
        "manifest_sha256": None,
    }


class FakeBetonClient:
    instances = 0
    last_instance = None

    def __init__(
        self,
        *,
        request_budget,
        max_retries,
        emit,
        **kwargs,
    ):
        type(self).instances += 1
        type(self).last_instance = self

        self.request_budget = request_budget
        self.max_retries = max_retries
        self.emit = emit
        self.request_count = 0
        self.calls = []

    def get_json(
        self,
        endpoint,
        params,
        *,
        endpoint_type,
        use_cache=True,
    ):
        if self.request_count >= self.request_budget:
            raise AssertionError("Fake client request budget exceeded")

        self.request_count += 1
        self.calls.append(
            {
                "endpoint": endpoint,
                "params": dict(params),
                "endpoint_type": endpoint_type,
                "use_cache": use_cache,
            }
        )

        return FetchResult(
            endpoint_type=endpoint_type,
            payload={
                "events": [{"id": 1001}],
                "markets": [{"id": 2001}],
                "odds": [{"id": 3001}],
            },
            http_status=200,
            cache_hit=False,
            elapsed_seconds=0.01,
        )


@patch(
    "data_collector.management.commands."
    "capture_beton_altenar_snapshot.BetonAltenarClient",
    FakeBetonClient,
)
@patch(
    "data_collector.management.commands."
    "capture_beton_altenar_snapshot.build_snapshot_api_context",
    fake_api_context,
)
class BetonSnapshotCaptureTests(SimpleTestCase):
    def setUp(self):
        FakeBetonClient.instances = 0
        FakeBetonClient.last_instance = None

        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.output_dir = Path(self.tempdir.name)

    def test_without_live_http_performs_zero_requests(self):
        stdout = StringIO()

        call_command(
            "capture_beton_altenar_snapshot",
            "--today",
            "--output-dir",
            str(self.output_dir),
            stdout=stdout,
        )

        self.assertEqual(FakeBetonClient.instances, 0)
        self.assertFalse(list(self.output_dir.rglob("*.json")))
        self.assertIn("No BETON request performed", stdout.getvalue())

    def test_live_today_performs_exactly_one_request(self):
        call_command(
            "capture_beton_altenar_snapshot",
            "--live-http",
            "--today",
            "--output-dir",
            str(self.output_dir),
            stdout=StringIO(),
        )

        client = FakeBetonClient.last_instance
        self.assertIsNotNone(client)
        self.assertEqual(client.request_budget, 1)
        self.assertEqual(client.max_retries, 0)
        self.assertEqual(client.request_count, 1)
        self.assertEqual(len(client.calls), 1)
        self.assertFalse(client.calls[0]["use_cache"])
        self.assertEqual(client.calls[0]["params"]["culture"], "en-GB")
        self.assertEqual(client.calls[0]["params"]["couponType"], 1)

    def test_live_tomorrow_is_one_request(self):
        call_command(
            "capture_beton_altenar_snapshot",
            "--live-http",
            "--tomorrow",
            "--output-dir",
            str(self.output_dir),
            stdout=StringIO(),
        )

        client = FakeBetonClient.last_instance
        self.assertEqual(client.request_count, 1)
        self.assertEqual(client.calls[0]["params"]["couponType"], 2)

    def test_explicit_date_uses_coupon_type_three_and_start_date(self):
        call_command(
            "capture_beton_altenar_snapshot",
            "--live-http",
            "--date",
            "2026-10-04",
            "--output-dir",
            str(self.output_dir),
            stdout=StringIO(),
        )

        client = FakeBetonClient.last_instance
        call = client.calls[0]

        self.assertEqual(client.request_count, 1)
        self.assertEqual(call["params"]["couponType"], 3)
        self.assertEqual(
            call["params"]["startDate"],
            "2026-10-03T21:00:00.000Z",
        )

    def test_snapshot_metadata_records_canonical_culture_and_counts(self):
        call_command(
            "capture_beton_altenar_snapshot",
            "--live-http",
            "--today",
            "--output-dir",
            str(self.output_dir),
            stdout=StringIO(),
        )

        metadata_files = list(
            self.output_dir.rglob("*.meta.json")
        )
        self.assertEqual(len(metadata_files), 1)

        metadata = json.loads(
            metadata_files[0].read_text(encoding="utf-8")
        )

        self.assertEqual(metadata["culture"], "en-GB")
        self.assertEqual(metadata["event_count"], 1)
        self.assertEqual(metadata["market_count"], 1)
        self.assertEqual(metadata["odd_count"], 1)
        self.assertEqual(metadata["http_status"], 200)
        self.assertEqual(metadata["request_params"]["sportId"], 66)
        self.assertEqual(metadata["api_context_schema_version"], "beton_api_context_v1")
        context_path = metadata_files[0].with_name(metadata["api_context_filename"])
        self.assertTrue(context_path.exists())

    def test_failed_request_leaves_no_final_manifest(self):
        class FailingClient(FakeBetonClient):
            def get_json(self, *args, **kwargs):
                self.request_count += 1
                raise BetonClientError("synthetic failure")

        with patch(
            "data_collector.management.commands.capture_beton_altenar_snapshot.BetonAltenarClient",
            FailingClient,
        ):
            with self.assertRaisesMessage(Exception, "synthetic failure"):
                call_command(
                    "capture_beton_altenar_snapshot", "--live-http", "--today",
                    "--output-dir", str(self.output_dir), stdout=StringIO(),
                )
        self.assertFalse(list(self.output_dir.rglob("*.api_context.json")))
