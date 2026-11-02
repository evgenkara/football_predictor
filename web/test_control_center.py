import hashlib
import hmac
import json
import tempfile
from contextlib import contextmanager
from datetime import timedelta
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from web.models import ControlTelemetrySnapshot


SECRET = "control-center-test-secret-32-bytes-long"


def envelope(*, observed_at=None, event_id=None):
    observed_at = observed_at or timezone.now()
    return {
        "schema_version": 1,
        "source": "local_collector",
        "event_id": str(event_id or uuid4()),
        "observed_at": observed_at.isoformat(),
        "payload": {
            "collectors": [{
                "name": "match_center", "status": "ok",
                "last_success_at": observed_at.isoformat(),
                "last_error_at": None, "detail": None,
            }],
            "quotas": [{
                "provider": "api_football", "status": "ok",
                "remaining": 7100, "limit": 7500, "used": 400,
                "observed_at": observed_at.isoformat(),
            }],
            "delivery": [{
                "name": "product_sync", "status": "ok",
                "last_ack_at": observed_at.isoformat(),
                "cursor": None, "detail": None,
            }],
            "system": {
                "memory_available_bytes": 2_000_000_000,
                "disk_free_bytes": 20_000_000_000,
                "disk_total_bytes": 100_000_000_000,
            },
        },
    }


def signed_headers(body, *, timestamp=None, secret=SECRET):
    timestamp = str(timestamp or int(timezone.now().timestamp()))
    digest = hmac.new(
        secret.encode(), timestamp.encode("ascii") + b"." + body,
        hashlib.sha256,
    ).hexdigest()
    return {
        "HTTP_X_MAGICSCORE_TIMESTAMP": timestamp,
        "HTTP_X_MAGICSCORE_SIGNATURE": "sha256=" + digest,
    }


@override_settings(MAGICSCORE_CONTROL_INGEST_SECRET=SECRET)
class ControlIngestTests(TestCase):
    def setUp(self):
        self.url = reverse("web:control-ingest")

    def post(self, value, **header_overrides):
        body = json.dumps(value, separators=(",", ":")).encode()
        headers = signed_headers(body)
        headers.update(header_overrides)
        return self.client.post(
            self.url, data=body, content_type="application/json", **headers
        )

    def test_valid_snapshot_is_saved_once_with_measurement_and_receipt_times(self):
        value = envelope()
        response = self.post(value)
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json(), {"ok": True})
        self.assertIn("private", response["Cache-Control"])
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(response["X-Robots-Tag"], "noindex,nofollow")
        row = ControlTelemetrySnapshot.objects.get()
        self.assertEqual(str(row.event_id), value["event_id"])
        self.assertEqual(row.observed_at.isoformat(), value["observed_at"])
        self.assertGreaterEqual(row.received_at, row.observed_at - timedelta(seconds=1))

        replay = self.post(value)
        self.assertEqual(replay.status_code, 409)
        self.assertEqual(ControlTelemetrySnapshot.objects.count(), 1)

    def test_missing_bad_or_stale_hmac_is_rejected_without_write(self):
        value = envelope()
        body = json.dumps(value, separators=(",", ":")).encode()
        self.assertEqual(
            self.client.post(self.url, body, content_type="application/json").status_code,
            401,
        )
        self.assertEqual(
            self.client.post(
                self.url, body, content_type="application/json",
                **signed_headers(body, secret="x" * 32),
            ).status_code,
            401,
        )
        old = int((timezone.now() - timedelta(minutes=6)).timestamp())
        self.assertEqual(
            self.client.post(
                self.url, body, content_type="application/json",
                **signed_headers(body, timestamp=old),
            ).status_code,
            401,
        )
        self.assertFalse(ControlTelemetrySnapshot.objects.exists())

    @override_settings(MAGICSCORE_CONTROL_INGEST_SECRET="")
    def test_missing_server_secret_fails_closed(self):
        self.assertEqual(self.post(envelope()).status_code, 503)
        self.assertFalse(ControlTelemetrySnapshot.objects.exists())

    def test_invalid_json_schema_oversize_and_method_are_rejected(self):
        malformed = b"{"
        response = self.client.post(
            self.url, malformed, content_type="application/json",
            **signed_headers(malformed),
        )
        self.assertEqual(response.status_code, 400)

        invalid = envelope()
        invalid["payload"]["password"] = "never allowed"
        self.assertEqual(self.post(invalid).status_code, 400)

        oversized = b"x" * (64 * 1024 + 1)
        self.assertEqual(
            self.client.post(
                self.url, oversized, content_type="application/json",
                **signed_headers(oversized),
            ).status_code,
            413,
        )
        valid = json.dumps(envelope()).encode()
        self.assertEqual(
            self.client.post(
                self.url, valid, content_type="text/plain",
                **signed_headers(valid),
            ).status_code,
            415,
        )
        self.assertEqual(self.client.get(self.url).status_code, 405)
        self.assertFalse(ControlTelemetrySnapshot.objects.exists())

    @patch("web.control_views.MAX_RETAINED_SNAPSHOTS", 2)
    def test_retention_keeps_only_latest_observations(self):
        now = timezone.now()
        for offset in range(3):
            self.assertEqual(
                self.post(envelope(observed_at=now + timedelta(seconds=offset))).status_code,
                202,
            )
        self.assertEqual(ControlTelemetrySnapshot.objects.count(), 2)


class ControlPageTests(TestCase):
    def setUp(self):
        users = get_user_model().objects
        self.superuser = users.create_user("owner", password="test", is_superuser=True, is_staff=True)
        self.user = users.create_user("member", password="test")
        self.url = reverse("web:control-center")

    def test_only_superuser_can_see_metrics(self):
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.client.force_login(self.superuser)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Нет данных")
        self.assertIn("private", response["Cache-Control"])
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(response["X-Robots-Tag"], "noindex,nofollow")

    def test_fresh_snapshot_renders_sections_and_values(self):
        value = envelope()
        ControlTelemetrySnapshot.objects.create(
            source=value["source"], event_id=value["event_id"],
            schema_version=1, observed_at=value["observed_at"], payload=value["payload"],
        )
        self.client.force_login(self.superuser)
        response = self.client.get(self.url)
        for text in ("Сборщики", "Квоты", "Доставка", "Система", "7100", "Связь активна"):
            self.assertContains(response, text)
        self.assertContains(response, 'content="noindex,nofollow"')

    def test_heartbeat_older_than_ten_minutes_is_not_ok(self):
        value = envelope(observed_at=timezone.now() - timedelta(minutes=11))
        ControlTelemetrySnapshot.objects.create(
            source=value["source"], event_id=value["event_id"],
            schema_version=1, observed_at=value["observed_at"], payload=value["payload"],
        )
        self.client.force_login(self.superuser)
        response = self.client.get(self.url)
        self.assertContains(response, "Нет связи")
        self.assertNotContains(response, "Связь активна")


class ControlCommandTests(TestCase):
    def _systemctl(self, *args, **kwargs):
        return SimpleNamespace(
            returncode=0,
            stdout=(
                "LoadState=loaded\nActiveState=inactive\nResult=success\n"
                "ExecMainStatus=0\nInactiveEnterTimestampUSec=1793610000000000\n"
                "ActiveEnterTimestampUSec=0\n"
            ),
        )

    def test_dry_run_reads_bounded_local_sources_and_does_no_http(self):
        output = StringIO()
        with tempfile.TemporaryDirectory() as folder:
            ledger = Path(folder) / "quota.json"
            ledger.write_text(json.dumps({
                "day": timezone.now().date().isoformat(),
                "remaining": 7000, "used": {"match_center": 100},
            }))
            with (
                patch.dict("os.environ", {
                    "API_FOOTBALL_QUOTA_LEDGER": str(ledger),
                    "API_FOOTBALL_DAILY_LIMIT": "7500",
                }),
                patch("data_collector.services.control_telemetry.subprocess.run", side_effect=self._systemctl),
                patch("data_collector.management.commands.send_control_telemetry.send_envelope") as transport,
                patch("data_collector.api_football.client.ApiFootballClient", autospec=True) as football_api,
            ):
                call_command("send_control_telemetry", stdout=output)
        transport.assert_not_called()
        football_api.assert_not_called()
        self.assertIn("DRY RUN:", output.getvalue())
        self.assertIn('"remaining": 7000', output.getvalue())

    @override_settings(
        MAGICSCORE_CONTROL_INGEST_SECRET=SECRET,
        MAGICSCORE_CONTROL_INGEST_URL="https://magicscore.example/control/ingest/",
    )
    def test_send_uses_one_bounded_transport(self):
        @contextmanager
        def response():
            yield SimpleNamespace(status=202)

        with (
            patch("data_collector.services.control_telemetry.subprocess.run", side_effect=self._systemctl),
            patch("data_collector.management.commands.send_control_telemetry.send_envelope", return_value=response()) as transport,
        ):
            call_command("send_control_telemetry", "--send", "--timeout", "3")
        self.assertEqual(transport.call_count, 1)
        self.assertEqual(transport.call_args.kwargs["timeout"], 3.0)
        self.assertLess(len(transport.call_args.kwargs["body"]), 64 * 1024)
