from django.core.management.base import BaseCommand

from predictions.services.model_arena.m17d_goal_market_router_shadow import (
    create_freeze,
)


class Command(BaseCommand):
    help = "Create one-time frozen M17D goal-market router contract."

    def handle(
        self,
        *args,
        **options,
    ):
        freeze, digest = (
            create_freeze()
        )

        self.stdout.write(
            "MAGICSCORE M17D PROSPECTIVE FREEZE"
        )

        self.stdout.write(
            f"Frozen at: {freeze['frozen_at']}"
        )

        self.stdout.write(
            f"Source commit: {freeze['source_commit']}"
        )

        self.stdout.write(
            f"M16D SHA256: {freeze['m16d_freeze_sha256']}"
        )

        self.stdout.write(
            f"M17C SHA256: {freeze['m17c_freeze_sha256']}"
        )

        self.stdout.write(
            f"M13U SHA256: {freeze['m13_freeze_sha256']}"
        )

        self.stdout.write(
            f"Checkpoints: {freeze['checkpoints']}"
        )

        self.stdout.write(
            f"Confirmatory gate: {freeze['confirmatory_gate']}"
        )

        self.stdout.write(
            f"SHA256: {digest}"
        )
