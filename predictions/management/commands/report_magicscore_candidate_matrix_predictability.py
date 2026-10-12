from django.core.management.base import BaseCommand

from predictions.services.model_arena.candidate_matrix_predictability_shadow import (
    REPORT_TXT,
    report,
)


class Command(BaseCommand):
    help = "Report Candidate Matrix predictability prospective shadow"

    def handle(self, *args, **options):
        report()

        self.stdout.write(
            REPORT_TXT.read_text(
                encoding="utf-8"
            )
        )
