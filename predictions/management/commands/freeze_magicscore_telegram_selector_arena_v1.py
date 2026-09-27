from django.core.management.base import BaseCommand

from predictions.services.telegram_selector_arena_v1 import (
    freeze_arena,
)


class Command(BaseCommand):
    help = (
        "Freeze prospective Telegram "
        "Selector Arena v1."
    )

    def handle(self, *args, **options):
        freeze = freeze_arena()

        self.stdout.write(
            "MAGICSCORE TELEGRAM SELECTOR ARENA v1 FREEZE"
        )

        self.stdout.write(
            f"Frozen at: {freeze['frozen_at']}"
        )

        self.stdout.write(
            f"Source commit: {freeze['source_commit']}"
        )

        self.stdout.write(
            "Reference N: "
            f"{freeze['reference_cohort']['n']}"
        )

        self.stdout.write(
            f"Cutpoints: {freeze['cutpoints']}"
        )

        self.stdout.write(
            f"M16G SHA: "
            f"{freeze['m16g_contract']['freeze_sha256']}"
        )

        self.stdout.write(
            f"SHA256: {freeze['sha256']}"
        )
