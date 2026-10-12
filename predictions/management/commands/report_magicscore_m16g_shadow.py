from pathlib import Path

from django.core.management.base import BaseCommand

from predictions.services.model_arena.m16g_fragility_shadow import (
    ROOT,
    write_report,
)


class Command(BaseCommand):
    help = "Report frozen prospective M16G 1X2 fragility evidence."

    def add_arguments(self, parser):
        parser.add_argument(
            "--root",
            default=str(ROOT),
        )

    def handle(self, *args, **options):
        _, text = write_report(
            root=Path(
                options["root"]
            )
        )

        self.stdout.write(text)
