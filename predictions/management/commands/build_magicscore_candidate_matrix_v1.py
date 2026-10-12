from django.core.management.base import BaseCommand

from predictions.services.model_arena.candidate_matrix_v1 import (
    REPORT_TXT,
    run,
)


class Command(BaseCommand):
    help = (
        "Build leakage-safe Magicscore "
        "Candidate Matrix v1"
    )

    def handle(self, *args, **options):
        report = run()

        self.stdout.write(
            REPORT_TXT.read_text(
                encoding="utf-8"
            )
        )

        self.stdout.write(
            self.style.SUCCESS(
                "Candidate Matrix v1 built: "
                f"{report['matrix']['rows']} rows"
            )
        )
