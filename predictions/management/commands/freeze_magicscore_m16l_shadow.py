from django.core.management.base import BaseCommand

from predictions.services.model_arena.m16l_temporal_movement_shadow import (
    create_freeze,
)


class Command(BaseCommand):
    help = "Create the one-time frozen M16L prospective contract."

    def handle(self, *args, **options):
        freeze, digest = create_freeze()

        self.stdout.write(
            "MAGICSCORE M16L PROSPECTIVE FREEZE"
        )

        self.stdout.write(
            f"Frozen at: {freeze['frozen_at']}"
        )

        self.stdout.write(
            f"Source commit: {freeze['source_commit']}"
        )

        self.stdout.write(
            f"Checkpoints: {freeze['checkpoints']}"
        )

        self.stdout.write(
            f"Gates: {freeze['gates']}"
        )

        self.stdout.write(
            f"SHA256: {digest}"
        )
