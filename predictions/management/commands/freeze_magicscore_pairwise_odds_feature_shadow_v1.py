from django.core.management.base import (
    BaseCommand,
    CommandError,
)

from predictions.services.model_arena.pairwise_odds_feature_shadow_v1 import (
    freeze_shadow,
)


class Command(BaseCommand):
    help = (
        "Freeze prospective Pairwise Odds "
        "Feature Shadow v1."
    )

    def handle(
        self,
        *args,
        **options,
    ):
        try:
            freeze = freeze_shadow()
        except Exception as exc:
            raise CommandError(
                str(exc)
            ) from exc

        self.stdout.write(
            "MAGICSCORE PAIRWISE ODDS "
            "FEATURE SHADOW v1 — FREEZE"
        )

        self.stdout.write(
            "prospective_start: "
            + freeze[
                "prospective_start"
            ]
        )

        self.stdout.write(
            "pairwise_freeze_sha256: "
            + freeze[
                "pairwise_freeze_sha256"
            ]
        )

        self.stdout.write(
            "NO HISTORICAL BACKFILL"
        )
