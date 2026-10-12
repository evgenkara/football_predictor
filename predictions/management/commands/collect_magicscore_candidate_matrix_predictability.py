from django.core.management.base import BaseCommand

from predictions.services.model_arena.candidate_matrix_predictability_shadow import (
    collect,
)


class Command(BaseCommand):
    help = "Collect frozen Candidate Matrix predictability prospective rows"

    def handle(self, *args, **options):
        counters, tiers = collect()

        self.stdout.write(
            "MAGICSCORE CANDIDATE MATRIX "
            "PREDICTABILITY COLLECT"
        )

        for key, value in counters.items():
            self.stdout.write(
                f"{key}: {value}"
            )

        self.stdout.write(
            f"tiers_new: {tiers}"
        )
