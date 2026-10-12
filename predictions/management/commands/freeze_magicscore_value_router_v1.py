from django.core.management.base import (
    BaseCommand,
    CommandError,
)

from predictions.services.model_arena.value_router_v1 import (
    FREEZE_PATH,
    freeze,
    sha256_file,
)


class Command(BaseCommand):
    help = (
        "Freeze Value Router v1 "
        "for prospective validation."
    )

    def handle(self, *args, **options):
        try:
            result = freeze()
        except Exception as exc:
            raise CommandError(
                str(exc)
            ) from exc

        self.stdout.write(
            "MAGICSCORE VALUE ROUTER v1 — FREEZE"
        )
        self.stdout.write(
            f"frozen_at: "
            f"{result['frozen_at']}"
        )
        self.stdout.write(
            "rules: 2"
        )
        self.stdout.write(
            "historical N: 77"
        )
        self.stdout.write(
            "historical ROI: +9.50%"
        )
        self.stdout.write(
            "positive folds: 5/6"
        )
        self.stdout.write(
            f"freeze: {FREEZE_PATH}"
        )
        self.stdout.write(
            "freeze_sha256: "
            f"{sha256_file(FREEZE_PATH)}"
        )
