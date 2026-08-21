from django.core.management.base import BaseCommand

from django.db.models import Q

from football.models import Match
from football.services.history import TeamHistoryCollector


class Command(BaseCommand):

    help = (
        "Collect historical matches for all opponents "
        "of a SofaScore team"
    )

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
            help="Historical pages per opponent",
        )

    def handle(self, *args, **options):

        team_id = options["team_id"]
        pages = options["pages"]

        if pages < 1:
            self.stderr.write(
                "--pages must be >= 1"
            )
            return

        # -----------------------------------------------------
        # Find our team
        # -----------------------------------------------------

        matches = Match.objects.filter(
            Q(home_team__sofascore_id=team_id)
            |
            Q(away_team__sofascore_id=team_id),
            status="finished",
        ).select_related(
            "home_team",
            "away_team",
        )

        opponents = {}

        for match in matches:

            if (
                match.home_team.sofascore_id
                == team_id
            ):
                opponent = match.away_team

            else:
                opponent = match.home_team

            opponents[
                opponent.sofascore_id
            ] = opponent

        self.stdout.write(
            self.style.NOTICE(
                f"Found {len(opponents)} opponents"
            )
        )

        # -----------------------------------------------------
        # Collect
        # -----------------------------------------------------

        total = len(opponents)

        collector = TeamHistoryCollector()

        for index, opponent in enumerate(
            opponents.values(),
            start=1,
        ):

            self.stdout.write("")

            self.stdout.write(
                self.style.NOTICE(
                    f"[{index}/{total}] "
                    f"{opponent.name} "
                    f"(SofaScore "
                    f"{opponent.sofascore_id})"
                )
            )

            try:

                result = collector.collect_team(
                    team_id=opponent.sofascore_id,
                    max_pages=pages,
                )

                self.stdout.write(
                    f"  Discovered: "
                    f"{result['discovered']}"
                )

                self.stdout.write(
                    f"  Existing: "
                    f"{result['already_in_db']}"
                )

                self.stdout.write(
                    f"  Collected: "
                    f"{result['collected']}"
                )

                self.stdout.write(
                    f"  Failed: "
                    f"{result['failed']}"
                )

            except KeyboardInterrupt:

                self.stdout.write(
                    self.style.WARNING(
                        "Collection interrupted."
                    )
                )

                break

            except Exception as exc:

                self.stderr.write(
                    self.style.ERROR(
                        f"ERROR: {exc}"
                    )
                )

        self.stdout.write("")

        self.stdout.write(
            self.style.SUCCESS(
                "Opponent collection finished."
            )
        )