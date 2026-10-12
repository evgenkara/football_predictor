from django.core.management.base import (
    BaseCommand,
    CommandError,
)

from predictions.services.model_arena.unified_market_pairwise_v2_shadow import (
    settle,
)


class Command(BaseCommand):
    help = (
        "Settle Unified Market "
        "Pairwise v2 prospective ledger."
    )

    def handle(self, *args, **options):
        try:
            result = settle()
        except Exception as exc:
            raise CommandError(
                str(exc)
            ) from exc

        for key, value in result.items():
            self.stdout.write(
                f"{key}: {value}"
            )
