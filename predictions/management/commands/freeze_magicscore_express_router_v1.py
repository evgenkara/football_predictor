from django.core.management.base import (
    BaseCommand,
    CommandError,
)

from predictions.services.model_arena.express_router_v1 import (
    FREEZE_PATH,
    freeze,
    sha256_file,
)


class Command(BaseCommand):
    help = (
        "Freeze Express Router v1 "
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
            "MAGICSCORE EXPRESS ROUTER v1 — FREEZE"
        )

        self.stdout.write(
            f"frozen_at: "
            f"{result['frozen_at']}"
        )

        self.stdout.write(
            "leg rule: "
            "1X2 H/A | 1.15 <= odds < 1.40"
        )

        self.stdout.write(
            "PRIMARY: 2-leg / max 1 per Kyiv day"
        )

        self.stdout.write(
            "SECONDARY: 3-leg / max 1 per Kyiv day"
        )

        self.stdout.write(
            "historical independent days: 6"
        )

        self.stdout.write(
            "historical 2-leg ROI: +36.10%"
        )

        self.stdout.write(
            "product_use: False"
        )

        self.stdout.write(
            f"freeze: {FREEZE_PATH}"
        )

        self.stdout.write(
            "freeze_sha256: "
            f"{sha256_file(FREEZE_PATH)}"
        )
