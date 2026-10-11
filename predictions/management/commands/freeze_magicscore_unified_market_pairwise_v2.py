from django.core.management.base import (
    BaseCommand,
    CommandError,
)

from predictions.services.model_arena.unified_market_pairwise_v2 import (
    FREEZE_PATH,
    MODEL_PATH,
    REPORT_PATH,
    TRAINING_ROWS_PATH,
    freeze_model,
    sha256_file,
)


class Command(BaseCommand):
    help = (
        "Freeze final historical Pairwise "
        "Unified Market Selector v2 for "
        "prospective validation."
    )

    def handle(self, *args, **options):
        try:
            freeze_model()
        except Exception as exc:
            raise CommandError(
                str(exc)
            ) from exc

        self.stdout.write(
            REPORT_PATH.read_text(
                encoding="utf-8"
            )
        )

        self.stdout.write(
            f"freeze: {FREEZE_PATH}"
        )
        self.stdout.write(
            f"model: {MODEL_PATH}"
        )
        self.stdout.write(
            f"training: "
            f"{TRAINING_ROWS_PATH}"
        )
        self.stdout.write(
            "freeze_sha256: "
            f"{sha256_file(FREEZE_PATH)}"
        )
