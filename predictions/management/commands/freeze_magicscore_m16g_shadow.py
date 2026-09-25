from pathlib import Path

from django.core.management.base import BaseCommand

from predictions.services.model_arena.m16g_fragility_shadow import (
    ROOT,
    create_freeze,
)


class Command(BaseCommand):
    help = "Create the one-time immutable M16G v1 prospective freeze."

    def add_arguments(self, parser):
        parser.add_argument(
            "--root",
            default=str(ROOT),
        )

    def handle(self, *args, **options):
        root = Path(
            options["root"]
        )

        freeze, digest = create_freeze(
            root=root
        )

        self.stdout.write(
            "MAGICSCORE M16G PROSPECTIVE FREEZE"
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
            f"SHA256: {digest}"
        )
