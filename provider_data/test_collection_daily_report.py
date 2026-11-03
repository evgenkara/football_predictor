"""Daily report proof: real fixture data, first-seen career, no HTTP."""
import json
from datetime import timedelta, timezone as UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.test import TestCase
from django.core.management import call_command
from django.utils import timezone

from provider_data.models import Provider
from provider_data.archive_models import (
    ProviderArchiveTask, ProviderArchiveReceipt, ProviderArchiveEntityObservation,
)
from provider_data.services.collection_daily_report import (
    build_report, quota_summary, read_cursors,
)


class DailyCollectionReportTests(TestCase):
    def setUp(self):
        self.day = timezone.now().astimezone(UTC.utc).date() - timedelta(days=1)
        self.low = datetime.combine(self.day, datetime.min.time(), tzinfo=UTC.utc)
        self.provider = Provider.objects.create(slug="api_football", name="API Football")
        self.task = ProviderArchiveTask.objects.create(
            provider=self.provider, request_hash="f" * 64,
            endpoint="/players", params={"id": 563, "season": self.day.year},
            resource_kind="player_season", resource_id="563",
        )
        self.receipt = ProviderArchiveReceipt.objects.create(
            provider=self.provider, task=self.task, endpoint="/players",
            params=self.task.params, http_status=200, raw_sha256="a"*64,
            observed_at=self.low + timedelta(hours=1),
        )
        ProviderArchiveEntityObservation.objects.create(
            provider=self.provider, receipt=self.receipt,
            entity_type="player", external_id="563", source_pointer="/response/0",
            observed_at=self.receipt.observed_at,
            data={
                "player": {"id": 563},
                "statistics": [
                    {"games": {"appearences": 4}, "league": {"season": self.day.year}}
                ],
            },
        )

    def test_first_seen_season_and_accounting_no_double_count(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            ledger = root / "logs/api_football_quota.json"
            path = ledger.parent / "api_football_quota_days"
            path.mkdir(parents=True)
            (path / (self.day.isoformat() + ".json")).write_text(json.dumps({
                "day": self.day.isoformat(), "remaining": 30000,
                "confirmed_api_limit": 75000,
                "quota_status_baselined_day": self.day.isoformat(),
                "used": {
                    "match_center": 100, "full_archive": 200,
                    "player_career": 170, "calendar": 10,
                },
            }))
            report, cursors = build_report(
                self.day, ledger_path=ledger, root=root,
                state_dir=root / "reports",
            )
            self.assertIn("LIVE / Match Center: 100", report)
            self.assertIn("Календарь: 10 · игроки: 170", report)
            self.assertIn("Прочий архив: 20", report)
            self.assertIn("Впервые заполнено игрок×сезон со статистикой: 1", report)
            self.assertIn("api_football: 1 HTTP, 1 ответов 2xx", report)
            self.assertEqual(cursors, {
                "career": None, "player": None, "archive": None,
            })

    def test_daily_preview_has_no_telegram_or_db_writes(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.dict("os.environ", {
                "MAGICSCORE_COLLECTOR_ROOT": str(root),
                "API_FOOTBALL_QUOTA_LEDGER": str(root / "quota.json"),
            }):
                with patch(
                    "data_collector.notifications.telegram.TelegramNotifier.send",
                    side_effect=AssertionError("Preview cannot send Telegram"),
                ):
                    from io import StringIO
                    stream = StringIO()
                    call_command(
                        "send_collection_telegram_report",
                        date=self.day.isoformat(), dry_run=True, stdout=stream,
                    )
                    self.assertIn("TELEGRAM=0 WRITES=0", stream.getvalue())
            self.assertFalse((root / "logs/magicscore_provider_daily_reports").exists())

    def test_telegram_retry_and_exactly_one_committed_report_per_day(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.dict("os.environ", {
                "MAGICSCORE_COLLECTOR_ROOT": str(root),
                "API_FOOTBALL_QUOTA_LEDGER": str(root / "quota.json"),
            }):
                with patch(
                    "provider_data.management.commands.send_collection_telegram_report.TelegramNotifier"
                ) as notifier:
                    bot = notifier.return_value
                    bot.enabled = True
                    bot.send.side_effect = [False, True]
                    from django.core.management.base import CommandError
                    with self.assertRaises(CommandError):
                        call_command(
                            "send_collection_telegram_report",
                            date=self.day.isoformat(),
                        )
                    folder = root / "logs/magicscore_provider_daily_reports"
                    marker = folder / (self.day.isoformat() + ".json")
                    self.assertFalse(marker.exists())
                    call_command(
                        "send_collection_telegram_report",
                        date=self.day.isoformat(),
                    )
                    self.assertTrue(marker.exists())
                    saved = json.loads(marker.read_text())
                    self.assertEqual(saved["summary"]["schema"], 1)
                    self.assertIn("upcoming_14d", saved["summary"]["product"])
                    self.assertEqual(
                        saved["summary"]["player"]["new_unique_seasons"], 1
                    )
                    call_command(
                        "send_collection_telegram_report",
                        date=self.day.isoformat(),
                    )
                    self.assertEqual(bot.send.call_count, 2)

    def test_invalid_or_future_date_rejected(self):
        from django.core.management.base import CommandError
        with self.assertRaises(CommandError):
            call_command(
                "send_collection_telegram_report", date="2999-01-01",
                dry_run=True,
            )
