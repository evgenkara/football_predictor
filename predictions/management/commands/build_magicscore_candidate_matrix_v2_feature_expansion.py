from django.core.management.base import BaseCommand

from predictions.services.model_arena.candidate_matrix_v2_feature_expansion import (
    REPORT_TXT,
    run,
)


class Command(BaseCommand):
    help = (
        "Build Candidate Matrix v2 "
        "Feature Expansion v1"
    )

    def handle(
        self,
        *args,
        **options,
    ):
        run()

        self.stdout.write(
            REPORT_TXT.read_text(
                encoding="utf-8"
            )
        )
