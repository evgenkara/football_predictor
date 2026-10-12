from django.core.management.base import (
    BaseCommand,
)

from predictions.services.telegram_selector_observation import (
    settle_from_db,
)


class Command(BaseCommand):
    help = (
        "Settle sent prospective Telegram "
        "selector observations."
    )

    def handle(self, *args, **options):
        result = settle_from_db()

        self.stdout.write(
            "MAGICSCORE TELEGRAM "
            "SELECTOR OBSERVATION SETTLE"
        )
        self.stdout.write(
            "Sent pairs: "
            f"{result['sent_pairs']}"
        )
        self.stdout.write(
            "New settlements: "
            f"{result['new_settlements']}"
        )
        self.stdout.write(
            "Pending: "
            f"{result['pending']}"
        )
