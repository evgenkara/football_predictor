from django.core.management.base import BaseCommand

from django.db.models import Q

from football.models import Match, Tournament
from football.services.history import TeamHistoryCollector


class Command(BaseCommand):

    help = (
        "Collect historical matches for all teams "
        "participating in a tournament"
    )

    def add_arguments(self, parser):

        parser.add_argument(
            "--tournament",
            type=int,
            required=True,
            help="SofaScore tournament ID",
        )

        parser.add_argument(
            "--pages",
            type=int,
            default=5,
            help="Historical pages per team",
        )

        parser.add_argument(
            "--team",
            type=int,
            default=None,
            help="Collect only this SofaScore team ID",
        )

    def handle(self, *args, **options):

        tournament_id = options["tournament"]
        pages = options["pages"]
        team_id = options["team"]

        if pages < 1:
            self.stderr.write(
                self.style.ERROR(
                    "--pages must be >= 1"
                )
            )
            return

        # ==================================================
        # TOURNAMENT
        # ==================================================

        tournament = (
            Tournament.objects
            .filter(
                sofascore_id=tournament_id
            )
            .first()
        )

        if tournament is None:

            self.stderr.write(
                self.style.ERROR(
                    f"Tournament "
                    f"{tournament_id} "
                    f"not found in database."
                )
            )

            return

        self.stdout.write(
            self.style.NOTICE(
                f"Tournament: "
                f"{tournament.name} "
                f"(SofaScore "
                f"{tournament.sofascore_id})"
            )
        )

        # ==================================================
        # FIND TEAMS
        # ==================================================

        matches = (
            Match.objects
            .filter(
                tournament=tournament,
                status="finished",
            )
            .select_related(
                "home_team",
                "away_team",
            )
        )

        teams = {}

        for match in matches:

            teams[
                match.home_team.sofascore_id
            ] = match.home_team

            teams[
                match.away_team.sofascore_id
            ] = match.away_team

        # Optional single-team mode.
        if team_id is not None:

            team = teams.get(team_id)

            if team is None:

                self.stderr.write(
                    self.style.ERROR(
                        f"Team {team_id} "
                        f"does not belong to "
                        f"{tournament.name} "
                        f"in the existing database."
                    )
                )

                return

            teams = {
                team_id: team
            }

        teams = dict(
            sorted(
                teams.items(),
                key=lambda item: item[1].name.lower(),
            )
        )

        # ==================================================
        # INFO
        # ==================================================

        self.stdout.write(
            f"Existing finished matches: "
            f"{matches.count()}"
        )

        self.stdout.write(
            f"Teams found: {len(teams)}"
        )

        self.stdout.write(
            f"Pages per team: {pages}"
        )

        # ==================================================
        # COLLECTOR
        # ==================================================

        collector = TeamHistoryCollector()

        total_pages = 0
        total_discovered = 0
        total_existing = 0
        total_collected = 0
        total_failed = 0

        # ==================================================
        # COLLECTION
        # ==================================================

        for index, team in enumerate(
            teams.values(),
            start=1,
        ):

            self.stdout.write("")

            self.stdout.write(
                self.style.NOTICE(
                    f"[{index}/{len(teams)}] "
                    f"{team.name} "
                    f"(SofaScore "
                    f"{team.sofascore_id})"
                )
            )

            try:

                result = collector.collect_team(
                    team_id=team.sofascore_id,
                    max_pages=pages,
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
                        f"[ERROR] "
                        f"{team.name}: {exc}"
                    )
                )

                total_failed += 1

                continue

            total_pages += result["pages"]
            total_discovered += result["discovered"]
            total_existing += result["already_in_db"]
            total_collected += result["collected"]
            total_failed += result["failed"]

            self.stdout.write(
                f"  Pages:       {result['pages']}"
            )

            self.stdout.write(
                f"  Discovered:  {result['discovered']}"
            )

            self.stdout.write(
                f"  Existing:    {result['already_in_db']}"
            )

            self.stdout.write(
                f"  Collected:   {result['collected']}"
            )

            self.stdout.write(
                f"  Failed:      {result['failed']}"
            )

        # ==================================================
        # SUMMARY
        # ==================================================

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
            f"Teams:        {len(teams)}"
        )

        self.stdout.write(
            f"Pages:        {total_pages}"
        )

        self.stdout.write(
            f"Discovered:   {total_discovered}"
        )

        self.stdout.write(
            f"Existing:     {total_existing}"
        )

        self.stdout.write(
            f"Collected:    {total_collected}"
        )

        self.stdout.write(
            f"Failed:       {total_failed}"
        )

        self.stdout.write(
            f"HTTP requests: "
            f"{collector.client.request_count}"
        )