import signal
import threading
import logging

from django.core.management.base import BaseCommand, CommandError

from data_collector.notifications.telegram import TelegramNotifier
from data_collector.services.telegram_control import CONTROL_COMMANDS, TelegramControlBot

logger = logging.getLogger(__name__)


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
            bot = TelegramControlBot(notifier, stop_event=stop)
            admin_scope = {"type": "chat", "chat_id": notifier.chat_id}
            for label, kwargs in (
                ("default", {}),
                ("admin chat", {"scope": admin_scope}),
                ("admin chat ru", {"scope": admin_scope, "language_code": "ru"}),
            ):
                try:
                    notifier.set_commands(CONTROL_COMMANDS, **kwargs)
                except Exception:
                    # Transport exceptions can include the bot token in their URL.
                    logger.warning("Magicscore Telegram %s command menu registration failed", label)
                else:
                    logger.info("Magicscore Telegram %s command menu registered", label)
            self.stdout.write("Magicscore Telegram listener started")
            bot.run()
        finally:
            signal.signal(signal.SIGTERM, previous)
            self.stdout.write("Magicscore Telegram listener stopped")
