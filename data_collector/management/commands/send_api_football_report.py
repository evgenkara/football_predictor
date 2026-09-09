from django.core.management.base import BaseCommand

from data_collector.models import ApiFootballHistoricalCursor
from data_collector.notifications.telegram import TelegramNotifier
from data_collector.services.telegram_reports import build_api_football_report


def historical_archive_progress(cursor):
    total = max(
        (cursor.end_date - cursor.start_date).days + 1,
        0,
    )

    if cursor.phase == ApiFootballHistoricalCursor.Phase.COMPLETE:
        return total, total, 0, 100.0

    completed = min(max(cursor.dates_completed, 0), total)
    remaining = max(total - completed, 0)
    percent = (completed / total * 100.0) if total else 100.0
    return total, completed, remaining, percent


class Command(BaseCommand):
    help = "Send API-Football pipeline health report to Telegram"

    def add_arguments(self, parser):
        parser.add_argument("--status", choices=["success", "failure"], default="success")
        parser.add_argument("--error", default="")

    def handle(self, *args, **options):
        notifier = TelegramNotifier()
        if not notifier.enabled:
            self.stdout.write("Telegram is not configured")
            return
        text = build_api_football_report(status=options["status"], error=options["error"])
        success = notifier.send(text)
        self.stdout.write("Telegram sent" if success else "Telegram failed")
