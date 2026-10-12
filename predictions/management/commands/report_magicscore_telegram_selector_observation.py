from django.core.management.base import (
    BaseCommand,
)

from predictions.services.telegram_selector_observation import (
    build_report,
)


class Command(BaseCommand):
    help = (
        "Report Telegram selector "
        "prospective observation ledger."
    )

    def handle(self, *args, **options):
        self.stdout.write(
            build_report()
        )
