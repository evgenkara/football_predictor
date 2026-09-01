from django.core.management.base import (
    BaseCommand,
)

from data_collector.notifications.telegram import (
    TelegramNotifier,
)


class Command(BaseCommand):

    help = "Test Telegram notifications"

    def handle(
        self,
        *args,
        **options,
    ):

        notifier = (
            TelegramNotifier()
        )

        if not notifier.enabled:

            self.stdout.write(
                self.style.ERROR(
                    "Telegram is not configured"
                )
            )

            return

        success = notifier.send(
            "⚽ Football Predictor\n\n"
            "Telegram notifications "
            "are working."
        )

        if success:

            self.stdout.write(
                self.style.SUCCESS(
                    "Telegram message sent"
                )
            )

        else:

            self.stdout.write(
                self.style.ERROR(
                    "Telegram message failed"
                )
            )
