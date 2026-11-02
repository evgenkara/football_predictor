import hashlib
import hmac
import json
import os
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
from data_collector.services.control_telemetry import (
    _delivery_row,
    _quota_row,
    _service_state,
)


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
                "name": "product_sync", "status": "unknown",
                "last_run_at": observed_at.isoformat(),
                "last_ack_at": None,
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

        false_ack = envelope()
        false_ack["payload"]["delivery"][0].update({
            "status": "ok",
            "last_ack_at": timezone.now().isoformat(),
        })
        self.assertEqual(self.post(false_ack).status_code, 400)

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
        for text in (
            "Сборщики", "Квоты", "Доставка", "Система", "7100",
            "Связь активна", "Последний успешный запуск",
        ):
            self.assertContains(response, text)
        self.assertNotContains(response, "Подтверждённый ACK")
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
                "SubState=dead\n"
                "ExecMainStatus=0\nInactiveEnterTimestampMonotonic=0\n"
                "ActiveEnterTimestampMonotonic=0\n"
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

    def test_quota_used_excludes_archive_reporting_categories_and_uses_fallback(self):
        now = timezone.now()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ledger = root / "logs/api_football_quota.json"
            ledger.parent.mkdir()
            ledger.write_text(json.dumps({
                "day": now.date().isoformat(),
                "remaining": 61_000,
                "used": {
                    "full_archive": 10_000,
                    "player_career": 8_000,
                    "calendar": 600,
                    "match_center": 2_000,
                    "odds": 400,
                },
                "confirmed_api_limit": 75_000,
                "quota_status_baselined_day": now.date().isoformat(),
            }))
            with patch.dict(os.environ, {
                "API_FOOTBALL_QUOTA_LEDGER": "",
                "API_FOOTBALL_DAILY_LIMIT": "75000",
            }):
                row = _quota_row(now, root)
        self.assertEqual(row["used"], 12_400)
        self.assertEqual(row["remaining"], 61_000)
        self.assertEqual(row["limit"], 75_000)
        self.assertEqual(row["status"], "ok")

    def test_unconfirmed_configured_paid_tier_is_not_displayed(self):
        now = timezone.now()
        with tempfile.TemporaryDirectory() as folder:
            ledger = Path(folder) / "quota.json"
            ledger.write_text(json.dumps({
                "day": now.date().isoformat(),
                "remaining": 7_000,
                "used": {},
            }))
            with patch.dict(os.environ, {
                "API_FOOTBALL_QUOTA_LEDGER": str(ledger),
                "API_FOOTBALL_DAILY_LIMIT": "75000",
            }):
                row = _quota_row(now, folder)
        self.assertIsNone(row["limit"])

    def test_active_running_service_is_not_reported_as_successful_cycle(self):
        completed = SimpleNamespace(
            returncode=0,
            stdout=(
                "LoadState=loaded\nActiveState=active\nSubState=running\n"
                "Result=success\nExecMainStatus=0\n"
                "InactiveEnterTimestampMonotonic=0\n"
                "ActiveEnterTimestampMonotonic=1000000\n"
            ),
        )
        with patch(
            "data_collector.services.control_telemetry.subprocess.run",
            return_value=completed,
        ):
            state = _service_state("continuous.service")
        self.assertEqual(state["status"], "unknown")
        self.assertIsNone(state["last_success_at"])
        self.assertIn("завершённый цикл не подтверждён", state["detail"])

    def test_successful_delivery_service_exit_is_not_remote_ack(self):
        finished = timezone.now().isoformat()
        with patch(
            "data_collector.services.control_telemetry._service_state",
            return_value={
                "status": "ok", "last_success_at": finished,
                "last_error_at": None, "detail": None,
            },
        ):
            row = _delivery_row(
                "product_sync", "product.service", now=timezone.now(),
                stale_after=timedelta(hours=7),
            )
        self.assertEqual(row["status"], "unknown")
        self.assertEqual(row["last_run_at"], finished)
        self.assertIsNone(row["last_ack_at"])
        self.assertIn("remote ACK отдельно не подтверждён", row["detail"])

    def test_ack_cursor_is_accepted_only_for_the_same_service_run(self):
        now = timezone.now()
        finished = now.isoformat()
        service_state = {
            "status": "ok", "last_success_at": finished,
            "last_error_at": None, "detail": None,
        }
        with patch(
            "data_collector.services.control_telemetry._service_state",
            return_value=service_state,
        ):
            matched = _delivery_row(
                "provider_archive", "provider.service", now=now,
                stale_after=timedelta(minutes=30), cursor=42,
                cursor_ack_at=(now - timedelta(minutes=1)).isoformat(),
            )
            unrelated = _delivery_row(
                "provider_archive", "provider.service", now=now,
                stale_after=timedelta(minutes=30), cursor=42,
                cursor_ack_at=(now - timedelta(hours=1)).isoformat(),
            )
        self.assertEqual(matched["status"], "ok")
        self.assertIsNotNone(matched["last_ack_at"])
        self.assertEqual(unrelated["status"], "unknown")
        self.assertIsNone(unrelated["last_ack_at"])

    def test_old_oneshot_success_is_reported_as_stale_problem(self):
        now = timezone.now()
        uptime = 10_000.0
        old_monotonic = int((uptime - 11 * 60) * 1_000_000)
        completed = SimpleNamespace(
            returncode=0,
            stdout=(
                "LoadState=loaded\nActiveState=inactive\nSubState=dead\n"
                "Result=success\nExecMainStatus=0\n"
                f"InactiveEnterTimestampMonotonic={old_monotonic}\n"
                "ActiveEnterTimestampMonotonic=0\n"
            ),
        )
        with (
            patch(
                "data_collector.services.control_telemetry.subprocess.run",
                return_value=completed,
            ),
            patch(
                "data_collector.services.control_telemetry._uptime_seconds",
                return_value=uptime,
            ),
        ):
            state = _service_state(
                "oneshot.service", now=now,
                stale_after=timedelta(minutes=10),
            )
        self.assertEqual(state["status"], "problem")
        self.assertEqual(state["detail"], "последний запуск устарел")
