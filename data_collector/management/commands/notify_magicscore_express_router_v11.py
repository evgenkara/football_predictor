"""Notify only the authorized technical Telegram chat of new Express v1.1 events."""
from django.core.management.base import BaseCommand, CommandError

from data_collector.notifications.telegram import TelegramNotifier
from data_collector.services.express_v11_telegram import deliver_updates


class Command(BaseCommand):
    help = "Send new Express v1.1 shadow tickets and settlement updates to tech Telegram"

    def add_arguments(self, parser):
        group = parser.add_mutually_exclusive_group()
        group.add_argument("--dry-run", action="store_true")
        group.add_argument("--baseline", action="store_true",
                           help="Mark current events as already seen without sending")

    def handle(self, *args, **options):
        try:
            result = deliver_updates(
                TelegramNotifier(),
                dry_run=options["dry_run"],
                baseline=options["baseline"],
            )
        except Exception as exc:
            # Do not leak notifier credentials or raw response errors.
            raise CommandError("Express v1.1 Telegram dispatch failed; check server logs") from None
        self.stdout.write(f"EXPRESS v1.1 TELEGRAM: {result['action']}")
        self.stdout.write(f"new={result['expresses']} settled={result['settlements']}")
        if options["dry_run"] and "preview" in result:
            self.stdout.write(result["preview"])
