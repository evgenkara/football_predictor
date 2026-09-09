import signal
import threading

from django.core.management.base import BaseCommand, CommandError

from data_collector.notifications.telegram import TelegramNotifier
from data_collector.services.telegram_control import TelegramControlBot


class Command(BaseCommand):
    help = "Run the read-only Magicscore Telegram command listener"

    def handle(self, *args, **options):
        notifier = TelegramNotifier()
        if not notifier.enabled or not notifier.allowed_user_ids:
            raise CommandError(
                "Configure TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID and TELEGRAM_ALLOWED_USER_IDS."
            )
        stop = threading.Event()
        previous = signal.signal(signal.SIGTERM, lambda *_: stop.set())
        try:
            self.stdout.write("Magicscore Telegram listener started")
            TelegramControlBot(notifier, stop_event=stop).run()
        finally:
            signal.signal(signal.SIGTERM, previous)
            self.stdout.write("Magicscore Telegram listener stopped")
