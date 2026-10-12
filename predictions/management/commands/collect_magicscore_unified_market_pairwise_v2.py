from django.core.management.base import (
    BaseCommand,
    CommandError,
)

from predictions.services.model_arena.unified_market_pairwise_v2_shadow import (
    collect,
)


class Command(BaseCommand):
    help = (
        "Collect append-only prospective "
        "Unified Market Pairwise v2 decisions."
    )

    def handle(self, *args, **options):
        try:
            result = collect()
        except Exception as exc:
            raise CommandError(
                str(exc)
            ) from exc

        self.stdout.write(
            "MAGICSCORE UNIFIED MARKET "
            "PAIRWISE v2 COLLECT"
        )

        self.stdout.write(
            f"matrix_rows: "
            f"{result['matrix_rows']}"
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
            "selected_new: "
            f"{result['selected_new']}"
        )

        self.stdout.write(
            "reasons: "
            f"{result['reasons']}"
        )
