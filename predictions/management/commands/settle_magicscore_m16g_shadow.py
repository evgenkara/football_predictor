from pathlib import Path

from django.core.management.base import BaseCommand

from predictions.services.model_arena.m16g_fragility_shadow import (
    ROOT,
    settle,
)


class Command(BaseCommand):
    help = "Append immutable settlements to the M16G prospective ledger."

    def add_arguments(self, parser):
        parser.add_argument(
            "--root",
            default=str(ROOT),
        )

    def handle(self, *args, **options):
        result = settle(
            root=Path(
                options["root"]
            )
        )

        self.stdout.write(
            "MAGICSCORE M16G PROSPECTIVE SETTLE"
        )
        self.stdout.write(
            f"Candidates: {result['candidates']}"
        )
        self.stdout.write(
            f"New settlements: {result['new_settlements']}"
        )
        self.stdout.write(
            f"Settled total: {result['settled_total']}"
        )
        self.stdout.write(
            f"Pending/reasons: {result['reasons']}"
        )
