from django.core.management.base import BaseCommand

from predictions.services.model_arena.m14_25_shadow import (
    REPORT_TXT_PATH,
    write_report,
)


class Command(BaseCommand):
    help = "Report prospective M14 O/U 2.5 selective shadow."

    def handle(self, *args, **options):
        write_report()

        self.stdout.write(
            REPORT_TXT_PATH.read_text(
                encoding="utf-8"
            )
        )
