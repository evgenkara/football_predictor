from django.core.management.base import (
    BaseCommand,
)

from predictions.services.telegram_selector_observation import (
    reconcile_sent_from_db,
)


class Command(BaseCommand):
    help = (
        "Reconcile exact sent Telegram "
        "deliveries into observation ledger."
    )

    def handle(self, *args, **options):
        result = reconcile_sent_from_db()

        self.stdout.write(
            "MAGICSCORE TELEGRAM "
            "SELECTOR OBSERVATION COLLECT"
        )
        self.stdout.write(
            "Delivery rows: "
            f"{result['delivery_rows']}"
        )
        self.stdout.write(
            "New SENT events: "
            f"{result['new_sent_events']}"
        )
