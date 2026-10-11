from django.core.management.base import BaseCommand

from predictions.services.model_arena.candidate_matrix_predictability_shadow import (
    settle,
)


class Command(BaseCommand):
    help = "Settle Candidate Matrix predictability prospective rows"

    def handle(self, *args, **options):
        counters = settle()

        self.stdout.write(
            "MAGICSCORE CANDIDATE MATRIX "
            "PREDICTABILITY SETTLE"
        )

        for key, value in counters.items():
            self.stdout.write(
                f"{key}: {value}"
            )
