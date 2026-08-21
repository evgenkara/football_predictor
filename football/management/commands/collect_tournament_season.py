from django.core.management.base import BaseCommand

from football.services.tournament_history import (
    TournamentSeasonCollector,
)


class Command(BaseCommand):

    help = (
        "Collect historical matches for "
        "a SofaScore tournament season"
    )

    def add_arguments(self, parser):

        parser.add_argument(
            "unique_tournament_id",
            type=int,
            help="SofaScore unique tournament ID",
        )

        parser.add_argument(
            "season_id",
            type=int,
            help="SofaScore season ID",
        )

        parser.add_argument(
            "--pages",
            type=int,
            default=None,
            help=(
                "Maximum number of pages. "
                "If omitted, collect all pages."
            ),
        )

    def handle(self, *args, **options):

        tournament_id = options[
            "unique_tournament_id"
        ]

        season_id = options["season_id"]

        pages = options["pages"]

        if pages is not None and pages < 1:

            self.stderr.write(
                self.style.ERROR(
                    "--pages must be >= 1"
                )
            )

            return

        self.stdout.write("")

        self.stdout.write(
            self.style.NOTICE(
                "======================================"
            )
        )

        self.stdout.write(
            self.style.NOTICE(
                "TOURNAMENT SEASON COLLECTION"
            )
        )

        self.stdout.write(
            self.style.NOTICE(
                "======================================"
            )
        )

        self.stdout.write(
            f"Unique tournament: "
            f"{tournament_id}"
        )

        self.stdout.write(
            f"Season: {season_id}"
        )

        self.stdout.write(
            f"Max pages: "
            f"{pages if pages else 'ALL'}"
        )

        self.stdout.write("")

        collector = TournamentSeasonCollector()

        try:

            result = collector.collect_season(
                unique_tournament_id=tournament_id,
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
                "======================================"
            )
        )

        self.stdout.write(
            self.style.SUCCESS(
                "COLLECTION FINISHED"
            )
        )

        self.stdout.write(
            self.style.SUCCESS(
                "======================================"
            )
        )

        self.stdout.write(
            f"Pages:        {result['pages']}"
        )

        self.stdout.write(
            f"Discovered:   {result['discovered']}"
        )

        self.stdout.write(
            f"Existing:     {result['existing']}"
        )

        self.stdout.write(
            f"Collected:    {result['collected']}"
        )

        self.stdout.write(
            f"Failed:       {result['failed']}"
        )

        self.stdout.write(
            f"HTTP requests: "
            f"{result['requests']}"
        )