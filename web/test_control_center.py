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
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from web.models import ControlTelemetrySnapshot
from data_collector.services.control_telemetry import (
    _delivery_row,
    _quota_row,
    _read_delivery_receipt,
    _service_state,
    build_control_envelope,
)
from data_collector.services.control_v3 import (
    _scheduled_success_stale, collector_rows, model_rows, quota_v3,
)
from web.control_views import _group_collectors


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


def v2_envelope(*, observed_at=None, cursors=(100, 200, 300), totals=(10, 20, 30)):
    observed_at = observed_at or timezone.now()
    value = envelope(observed_at=observed_at)
    value["schema_version"] = 2
    rows = []
    for name, cursor, total in zip(("career", "player", "archive"), cursors, totals):
        rows.append({
            "name": name, "status": "ok",
            "last_run_at": observed_at.isoformat(),
            "last_confirmed_ack_at": observed_at.isoformat(),
            "cursor": cursor, "records_acked_total": total,
            "schema": 6, "kind": "provider_archive_delta_v1",
            "run_id": str(uuid4()), "source_sha": "a" * 64,
            "objects": 5, "detail": None,
        })
    value["payload"]["delivery"] = [{
        "name": "product_sync", "status": "ok",
        "last_run_at": observed_at.isoformat(),
        "last_confirmed_ack_at": observed_at.isoformat(),
        "cursor": None, "records_acked_total": None,
        "schema": 5, "kind": "product_snapshot_v1",
        "run_id": str(uuid4()), "source_sha": "b" * 64,
        "objects": 123, "detail": None,
    }, {
        "name": "live_delta", "status": "unknown",
        "last_run_at": None, "last_confirmed_ack_at": None,
        "cursor": None, "records_acked_total": None,
        "schema": None, "kind": None, "run_id": None,
        "source_sha": None, "objects": None, "detail": None,
    }, *rows]
    return value


def v3_envelope(*, observed_at=None):
    value = v2_envelope(observed_at=observed_at)
    value["schema_version"] = 3
    value["payload"]["collectors"] = []
    value["payload"]["quotas"] = []
    value["payload"]["data"] = []
    value["payload"]["models"] = []
    value["payload"]["system"] = {
        "host": "local_workstation", "memory_available_bytes": None,
        "memory_total_bytes": None, "disk_free_bytes": None,
        "disk_total_bytes": None, "load_average": None,
        "temperature_celsius": None, "uptime_seconds": None,
        "vps_observed_at": None, "vps_status": "missing",
    }
    return value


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

    def test_v2_is_accepted_and_incomplete_or_private_evidence_is_rejected(self):
        value = v2_envelope()
        self.assertEqual(self.post(value).status_code, 202)
        self.assertEqual(ControlTelemetrySnapshot.objects.get().schema_version, 2)

        incomplete = v2_envelope()
        incomplete["payload"]["delivery"][0]["source_sha"] = None
        self.assertEqual(self.post(incomplete).status_code, 400)

        private = v2_envelope()
        private["payload"]["delivery"][0]["log_path"] = "/private/log"
        self.assertEqual(self.post(private).status_code, 400)

    def test_v3_is_accepted_without_breaking_v1_or_v2(self):
        self.assertEqual(self.post(envelope()).status_code, 202)
        self.assertEqual(self.post(v2_envelope()).status_code, 202)
        self.assertEqual(self.post(v3_envelope()).status_code, 202)
        self.assertEqual(
            set(ControlTelemetrySnapshot.objects.values_list("schema_version", flat=True)),
            {1, 2, 3},
        )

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

    def test_v2_renders_independent_cards_and_verified_progress_history(self):
        now = timezone.now()
        for offset, cursors, totals in (
            (-25, (90, 180, 290), (1, 2, 3)),
            (-2, (95, 190, 295), (4, 8, 10)),
            (0, (100, 200, 300), (9, 15, 20)),
        ):
            value = v2_envelope(
                observed_at=now + timedelta(hours=offset), cursors=cursors, totals=totals
            )
            ControlTelemetrySnapshot.objects.create(
                source=value["source"], event_id=value["event_id"], schema_version=2,
                observed_at=value["observed_at"], payload=value["payload"],
            )
        self.client.force_login(self.superuser)
        response = self.client.get(self.url)
        for text in ("Full Product Sync", "Карьеры", "Игроки", "Архив", "История прогресса"):
            self.assertContains(response, text)
        career = next(row for row in response.context["payload"]["delivery"] if row["name"] == "career")
        player = next(row for row in response.context["payload"]["delivery"] if row["name"] == "player")
        self.assertEqual(career["cursor_delta"], 5)
        self.assertEqual(career["records_acked_24h"], 8)
        self.assertEqual(player["cursor_delta"], 10)
        self.assertNotContains(response, "/private/")

    def test_v3_renders_live_delta_honest_quota_data_and_model_metrics(self):
        now = timezone.now()
        value = v3_envelope(observed_at=now)
        value["payload"]["quotas"] = [{
            "provider": "api_football", "status": "stale",
            "provider_limit": 75000, "provider_used": None,
            "provider_remaining": None, "provider_confirmed_at": (now - timedelta(hours=1)).isoformat(),
            "provider_provenance": "/status", "ledger_day": now.date().isoformat(),
            "ledger_remaining": 21000, "ledger_used": 13000,
            "ledger_observed_at": now.isoformat(), "discrepancy": None,
            "safety_reserve": 1000,
            "budgets": [{"name": "live", "cap": 6500, "used": 600}],
            "detail": "provider remaining/used не сохранены",
        }]
        value["payload"]["data"] = [{
            "name": "live_delta_local", "status": "local",
            "observed_at": now.isoformat(), "value": None, "total": None,
            "detail": "локальный checkpoint; VPS ACK не подтверждён",
            "provenance": "live_delta_checkpoint",
        }]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "artifacts/model_arena/totals_m14_v1"
            path.mkdir(parents=True)
            (path / "m14_25_prospective_report.json").write_text(json.dumps({
                "freeze_sha256": "b" * 64,
                "counts": {"candidate_matches": 20, "candidate_rows": 20},
                "policies": {"M14_P65": {
                    "selected": 20, "settled": 10, "pending": 10,
                    "accuracy": .6, "brier": .2,
                }},
            }))
            value["payload"]["models"] = model_rows(folder)
        ControlTelemetrySnapshot.objects.create(
            source=value["source"], event_id=value["event_id"], schema_version=3,
            observed_at=value["observed_at"], payload=value["payload"],
        )
        self.client.force_login(self.superuser)
        response = self.client.get(self.url)
        for text in (
            "Provider verified", "UNKNOWN", "Ledger accounting", "LIVE Delta",
            "Remote ACK", "Модели и результаты", "m14_totals_25", "prospective",
            "Малая или неподтверждённая выборка", "Поступление данных",
        ):
            self.assertContains(response, text)
        self.assertNotContains(response, "provider verified: 21000")
        self.assertRegex(
            response.content.decode("utf-8"),
            r"/static/web/control-center\\.css\\?v=[0-9a-f]{12}",
        )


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
        self.assertIn('"ledger_remaining": 7000', output.getvalue())
        self.assertIn('"provider_remaining": null', output.getvalue())

    def test_three_ack_receipts_are_independent_and_cursor_only_is_not_green(self):
        now = timezone.now()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            receipts = root / "artifacts/provider_product_delivery"
            receipts.mkdir(parents=True)
            (receipts / "v1.cursor").write_text("999\n")
            for name, cursor, total in (("career", 11, 3), ("player", 22, 4)):
                (receipts / f"{name}_v1.receipt.json").write_text(json.dumps({
                    "version": 1, "name": name,
                    "last_success_at": now.isoformat(), "received_at": now.isoformat(),
                    "schema": 6, "kind": "provider_archive_delta_v1",
                    "run_id": str(uuid4()), "source_sha": "a" * 64,
                    "objects": 2, "cursor": cursor, "records_acked_total": total,
                }))
            with patch(
                "data_collector.services.control_telemetry.subprocess.run",
                side_effect=self._systemctl,
            ):
                value = build_control_envelope(project_root=root, now=now)
        rows = {row["name"]: row for row in value["payload"]["delivery"]}
        self.assertEqual(value["schema_version"], 3)
        self.assertEqual(rows["career"]["cursor"], 11)
        self.assertEqual(rows["player"]["cursor"], 22)
        self.assertEqual(rows["archive"]["status"], "unknown")
        self.assertIsNone(rows["archive"]["cursor"])

    def test_stale_or_mismatched_receipt_never_claims_ok(self):
        now = timezone.now()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "receipt.json"
            value = {
                "version": 1, "name": "career",
                "last_success_at": (now - timedelta(hours=1)).isoformat(),
                "received_at": (now - timedelta(hours=1)).isoformat(),
                "schema": 6, "kind": "provider_archive_delta_v1",
                "run_id": str(uuid4()), "source_sha": "a" * 64,
                "objects": 1, "cursor": 10, "records_acked_total": 1,
            }
            path.write_text(json.dumps(value))
            self.assertIsNotNone(_read_delivery_receipt(path, expected_name="career"))
            self.assertIsNone(_read_delivery_receipt(path, expected_name="player"))
            value["schema"] = 5
            path.write_text(json.dumps(value))
            self.assertIsNone(_read_delivery_receipt(path, expected_name="career"))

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

    def test_v3_quota_separates_stale_provider_proof_and_local_accounting(self):
        now = timezone.now()
        with tempfile.TemporaryDirectory() as folder:
            ledger = Path(folder) / "quota.json"
            ledger.write_text(json.dumps({
                "day": now.date().isoformat(), "remaining": 21_984,
                "confirmed_api_limit": 75_000,
                "quota_status_baselined_day": now.date().isoformat(),
                "quota_status_baselined_utc": (now - timedelta(hours=1)).isoformat(),
                "used": {
                    "full_archive": 12_100, "player_career": 12_100,
                    "calendar": 700, "match_center": 591, "odds": 90,
                },
            }))
            with patch.dict(os.environ, {"API_FOOTBALL_QUOTA_LEDGER": str(ledger)}):
                row = quota_v3(now, folder)
        self.assertEqual(row["status"], "stale")
        self.assertEqual(row["provider_limit"], 75_000)
        self.assertIsNone(row["provider_remaining"])
        self.assertIsNone(row["provider_used"])
        self.assertIsNone(row["discrepancy"])
        self.assertEqual(row["ledger_remaining"], 21_984)
        self.assertEqual(row["ledger_used"], 12_781)
        budgets = {item["name"]: item for item in row["budgets"]}
        self.assertEqual(budgets["archive_family"]["used"], 12_100)
        self.assertIsNone(budgets["player"]["used"])
        self.assertIsNone(budgets["calendar"]["used"])

    def test_v3_model_export_reads_report_only_and_preserves_price_n(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "artifacts/model_arena/totals_m14_v1"
            path.mkdir(parents=True)
            (path / "m14_25_prospective_report.json").write_text(json.dumps({
                "experiment": "m14", "freeze_sha256": "a" * 64,
                "counts": {"candidate_matches": 120, "candidate_rows": 150},
                "policies": {"M14_P65": {
                    "selected": 110, "settled": 100, "pending": 10,
                    "accuracy": .6, "brier": .22, "logloss": .64,
                    "average_odds": 1.8, "profit_units": 8.0, "roi": .08,
                }},
            }))
            rows = model_rows(folder)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["cohort"], "prospective")
        self.assertEqual(row["settled"], 100)
        self.assertEqual(row["wins"], 60)
        self.assertEqual(row["losses"], 40)
        self.assertEqual(row["roi_n"], 100)
        self.assertEqual(row["brier_n"], 100)
        self.assertFalse(row["sample_warning"])

    def test_model_export_keeps_historical_and_backtest_cohorts_separate(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            historical = root / "artifacts/model_lab/v091_modernization_v1"
            historical.mkdir(parents=True)
            (historical / "final_report.json").write_text(json.dumps({
                "base_commit": "c" * 40,
                "frozen_v091": {"reconciliation": {"historical_cohort": {
                    "n": 100, "accuracy": .6, "brier": .55,
                    "log_loss": .9, "ece_10": .03,
                }}},
            }))
            backtest = root / "artifacts/model_arena/deep_signal_m20_v1"
            backtest.mkdir(parents=True)
            (backtest / "report.json").write_text(json.dumps({
                "results": {"HOLDOUT": {
                    "SELECTED": {"n": 80, "accuracy": .55, "brier": .58, "ll": .95},
                    "MARKET_T6": {"n": 80, "accuracy": .57, "brier": .56, "ll": .92},
                }},
            }))
            rows = {row["cohort"]: row for row in model_rows(root)}
        self.assertEqual(set(rows), {"historical", "backtest"})
        self.assertEqual(rows["historical"]["data_status"], "historical_aligned")
        self.assertEqual(rows["historical"]["brier_n"], 100)
        self.assertIsNone(rows["historical"]["roi"])
        self.assertEqual(rows["backtest"]["market_brier"], .56)
        self.assertEqual(rows["backtest"]["brier"], .58)
        self.assertIsNone(rows["backtest"]["roi_n"])

    def test_policy_disabled_service_is_not_an_incident_or_false_success(self):
        metadata = {
            "magicscore-goal.service": {
                "Id": "magicscore-goal.service", "LoadState": "loaded",
                "ActiveState": "inactive", "Result": "success", "ExecMainStatus": "0",
            },
            "magicscore-goal.timer": {
                "Id": "magicscore-goal.timer", "LoadState": "loaded",
                "UnitFileState": "disabled",
            },
        }
        with patch("data_collector.services.control_v3._systemd_metadata", return_value=metadata):
            rows = collector_rows(timezone.now(), 10_000)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["name"], "goal")
        self.assertEqual(rows[0]["status"], "disabled")
        self.assertFalse(rows[0]["unit_running"])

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


class ControlV31RegressionTests(SimpleTestCase):
    def test_stale_success_when_new_timer_trigger_followed_last_exit(self):
        now = timezone.now()
        success = (now - timedelta(hours=2)).isoformat()
        trigger = (now - timedelta(minutes=10)).isoformat()
        future = (now + timedelta(minutes=10)).isoformat()
        self.assertTrue(_scheduled_success_stale(now, success, trigger, future))

    def test_daily_timer_success_is_not_falsely_stale_before_next_run(self):
        now = timezone.now()
        success = (now - timedelta(hours=5)).isoformat()
        trigger = (now - timedelta(hours=5, minutes=1)).isoformat()
        future = (now + timedelta(hours=19)).isoformat()
        self.assertFalse(_scheduled_success_stale(now, success, trigger, future))

    def test_missing_timer_evidence_does_not_invent_outage(self):
        now = timezone.now()
        success = (now - timedelta(days=2)).isoformat()
        self.assertFalse(_scheduled_success_stale(now, success, None, None))

    def test_service_groups_preserve_all_rows_and_expand_problem_groups(self):
        rows = [
            {"name": "free_odds", "status": "problem", "unit_running": False},
            {"name": "match_center", "status": "ok", "unit_running": False},
            {"name": "bsd", "status": "unknown", "unit_running": True},
            {"name": "unregistered_service", "status": "unknown", "unit_running": False},
        ]
        groups = _group_collectors(rows)
        self.assertEqual(sum(len(group["rows"]) for group in groups), len(rows))
        self.assertEqual(sum(group["problem_count"] for group in groups), 1)
        self.assertEqual(sum(group["running_count"] for group in groups), 1)
        self.assertEqual(
            {row["display_name"] for group in groups for row in group["rows"]},
            {"Бесплатные коэффициенты", "Матч-центр", "BSD", "unregistered_service"},
        )
