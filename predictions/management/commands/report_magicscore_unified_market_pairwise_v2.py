from django.core.management.base import (
    BaseCommand,
    CommandError,
)

from predictions.services.model_arena.unified_market_pairwise_v2_shadow import (
    REPORT_TXT_PATH,
    report,
)


class Command(BaseCommand):
    help = (
        "Report Unified Market "
        "Pairwise v2 prospective performance."
    )

    def handle(self, *args, **options):
        try:
            report()
        except Exception as exc:
            raise CommandError(
                str(exc)
            ) from exc

        self.stdout.write(
            REPORT_TXT_PATH.read_text(
                encoding="utf-8"
            )
        )
