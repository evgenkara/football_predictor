from django.core.management.base import BaseCommand, CommandError

from predictions.services.model_arena.m17_v3_predictability_shadow import (
    collect_candidates,
)


class Command(BaseCommand):
    help = "Collect frozen M17-v3 predictability candidates."

    def handle(self, *args, **options):
        try:
            result = collect_candidates()
        except Exception as exc:
            raise CommandError(
                f"M17-v3 collect failed: {exc}"
            ) from exc

        self.stdout.write(
            "MAGICSCORE M17-v3 PROSPECTIVE COLLECT"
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
            f"tiers_new: {result['tiers_new']}"
        )
        self.stdout.write(
            f"reasons: {result['reasons']}"
        )
