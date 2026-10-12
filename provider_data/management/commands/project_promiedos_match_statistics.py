"""Offline bridge of verified independent Gamecenter stats into Match Center."""
from django.core.management.base import BaseCommand
from provider_data.services.promiedos_statistics_bridge import (
    project_gamecenter_statistics,
)


class Command(BaseCommand):
    help = "Project verified existing Promiedos statistics, zero HTTP."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--limit", type=int, default=250)

    def handle(self, *args, **options):
        if not options["apply"]:
            self.stdout.write(
                "PROMIEDOS STATS: preview only; --apply projects existing RAW, no HTTP"
            )
            return
        eligible, updated, skipped = project_gamecenter_statistics(
            limit=options["limit"],
        )
        self.stdout.write(
            "PROMIEDOS STATS: candidates=%d updated=%d skipped=%d HTTP=0" % (
                eligible, updated, skipped,
            )
        )
