from django.core.management.base import BaseCommand

from data_collector.notifications.telegram import TelegramNotifier
from data_collector.services.telegram_reports import build_api_football_report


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
