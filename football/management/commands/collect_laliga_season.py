from django.core.management.base import BaseCommand

from football.services.season_history import (
    SeasonHistoryCollector,
)


class Command(BaseCommand):

    help = "Collect all matches for a LaLiga season"

    def add_arguments(self, parser):

        parser.add_argument(
            "season_id",
            type=int,
            help="SofaScore season ID",
        )

        parser.add_argument(
            "--pages",
            type=int,
            default=None,
            help="Maximum number of pages",
        )

    def handle(self, *args, **options):

        season_id = options["season_id"]
        pages = options["pages"]

        self.stdout.write(
            self.style.NOTICE(
                f"Collecting LaLiga season "
                f"{season_id}"
            )
        )

        if pages:
            self.stdout.write(
                f"Maximum pages: {pages}"
            )
        else:
            self.stdout.write(
                "Pages: ALL"
            )

        collector = SeasonHistoryCollector()

        try:

            result = collector.collect_season(
                tournament_id=36,
                season_id=season_id,
                max_pages=pages,
            )

        except KeyboardInterrupt:

            self.stdout.write(
                self.style.WARNING(
                    "Collection interrupted."
                )
            )

            return

        self.stdout.write("")

        self.stdout.write(
            self.style.SUCCESS(
                "Collection finished."
            )
        )

        self.stdout.write(
            f"Pages: {result['pages']}"
        )

        self.stdout.write(
            f"Discovered: {result['discovered']}"
        )

        self.stdout.write(
            f"Existing: {result['existing']}"
        )

        self.stdout.write(
            f"Collected: {result['collected']}"
        )

        self.stdout.write(
            f"Failed: {result['failed']}"
        )

        self.stdout.write(
            f"HTTP requests: "
            f"{result['requests']}"
        )