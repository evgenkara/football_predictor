from django.core.management.base import BaseCommand, CommandError

from football.services.history import TeamHistoryCollector


class Command(BaseCommand):
    help = "Collect historical matches for a SofaScore team"

    def add_arguments(self, parser):
        parser.add_argument(
            "team_id",
            type=int,
            help="SofaScore team ID",
        )

        parser.add_argument(
            "--pages",
            type=int,
            default=1,
            help="Number of historical pages to collect",
        )

    def handle(self, *args, **options):
        team_id = options["team_id"]
        pages = options["pages"]

        if pages < 1:
            raise CommandError(
                "--pages must be >= 1"
            )

        self.stdout.write(
            self.style.NOTICE(
                f"Starting collection for team "
                f"{team_id}"
            )
        )

        self.stdout.write(
            f"Pages: {pages}"
        )

        collector = TeamHistoryCollector()

        try:
            result = collector.collect_team(
                team_id=team_id,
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
            f"Already in DB: "
            f"{result['already_in_db']}"
        )

        self.stdout.write(
            f"Collected: {result['collected']}"
        )

        self.stdout.write(
            f"Failed: {result['failed']}"
        )

        self.stdout.write(
            f"Sofascore requests: "
            f"{result['requests']}"
        )