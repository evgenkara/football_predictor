from django.core.management.base import BaseCommand, CommandError

from predictions.services.model_arena.m17_v3_predictability_shadow import (
    settle_candidates,
)


class Command(BaseCommand):
    help = "Settle frozen M17-v3 predictability candidates."

    def handle(self, *args, **options):
        try:
            result = settle_candidates()
        except Exception as exc:
            raise CommandError(
                f"M17-v3 settle failed: {exc}"
            ) from exc

        self.stdout.write(
            "MAGICSCORE M17-v3 PROSPECTIVE SETTLE"
        )
        self.stdout.write(
            f"existing: {result['existing']}"
        )
        self.stdout.write(
            f"new: {result['new']}"
        )
        self.stdout.write(
            f"total: {result['total']}"
        )
        self.stdout.write(
            f"reasons: {result['reasons']}"
        )
