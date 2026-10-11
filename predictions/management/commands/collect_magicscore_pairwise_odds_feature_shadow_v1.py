from django.core.management.base import (
    BaseCommand,
    CommandError,
)

from predictions.services.model_arena.pairwise_odds_feature_shadow_v1 import (
    collect,
)


class Command(BaseCommand):
    help = (
        "Collect append-only prospective "
        "Pairwise Odds Feature Shadow v1."
    )

    def handle(
        self,
        *args,
        **options,
    ):
        try:
            result = collect()
        except Exception as exc:
            raise CommandError(
                str(exc)
            ) from exc

        self.stdout.write(
            "MAGICSCORE PAIRWISE ODDS "
            "FEATURE SHADOW v1 — COLLECT"
        )

        self.stdout.write(
            f"pairwise_candidates: "
            f"{result['pairwise_candidates']}"
        )

        self.stdout.write(
            f"eligible: "
            f"{result['eligible']}"
        )

        self.stdout.write(
            f"existing: "
            f"{result['existing']}"
        )

        self.stdout.write(
            f"new: "
            f"{result['new']}"
        )

        self.stdout.write(
            f"counters: "
            f"{result['counters']}"
        )
