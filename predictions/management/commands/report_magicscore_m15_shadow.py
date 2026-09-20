from django.core.management.base import BaseCommand

from predictions.services.model_arena.m15_double_chance_shadow import (
    REPORT_TXT_PATH,
    write_report,
)


class Command(BaseCommand):
    help = "Report prospective M15 Double Chance shadow."

    def handle(self, *args, **options):
        write_report()

        self.stdout.write(
            REPORT_TXT_PATH.read_text(
                encoding="utf-8"
            )
        )
