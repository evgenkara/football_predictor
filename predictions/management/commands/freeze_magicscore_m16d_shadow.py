from django.core.management.base import (
    BaseCommand,
)

from django.utils import timezone

from predictions.services.model_arena.m16d_shadow import (
    ROOT,
    create_freeze,
)


class Command(BaseCommand):
    help = (
        "Create the one-time frozen M16D "
        "prospective shadow estimator."
    )

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--root",
            default=str(ROOT),
        )

    def handle(
        self,
        *args,
        **options,
    ):
        freeze, digest = create_freeze(
            options["root"],
            now=timezone.now(),
        )

        self.stdout.write(
            "MAGICSCORE M16D "
            "PROSPECTIVE FREEZE"
        )

        self.stdout.write(
            f"Frozen at: "
            f"{freeze['frozen_at']}"
        )

        self.stdout.write(
            f"Training cutoff: "
            f"{freeze['training_cutoff_exclusive']}"
        )

        self.stdout.write(
            f"Training matches: "
            f"{freeze['training_matches']}"
        )

        self.stdout.write(
            f"Source commit: "
            f"{freeze['source_commit']}"
        )

        self.stdout.write(
            f"SHA256: {digest}"
        )
