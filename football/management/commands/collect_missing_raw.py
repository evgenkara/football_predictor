from django.core.management.base import BaseCommand

from football.models import Match, RawMatchData
from football.services.tournament_history import TournamentSeasonCollector


class Command(BaseCommand):
    help = "Collect missing raw datasets for matches already stored in DB"

    def add_arguments(self, parser):
        parser.add_argument(
            "--tournament",
            type=int,
            required=True,
            help="Tournament SofaScore ID, e.g. 36 for LaLiga",
        )

        parser.add_argument(
            "--season",
            type=int,
            required=True,
            help="Season SofaScore ID",
        )

        parser.add_argument(
            "--limit",
            type=int,
            default=None,
            help="Maximum number of matches to process",
        )

    def handle(self, *args, **options):

        tournament_id = options["tournament"]
        season_id = options["season"]
        limit = options["limit"]

        matches = (
            Match.objects
            .filter(
                tournament__sofascore_id=tournament_id,
                season__sofascore_id=season_id,
                status="finished",
            )
            .select_related(
                "home_team",
                "away_team",
                "season",
            )
            .order_by("start_timestamp")
        )

        total = matches.count()

        if limit:
            matches = matches[:limit]

        self.stdout.write("")
        self.stdout.write("=" * 60)
        self.stdout.write("RAW DATA COLLECTION")
        self.stdout.write("=" * 60)
        self.stdout.write(f"Tournament: {tournament_id}")
        self.stdout.write(f"Season:     {season_id}")
        self.stdout.write(f"Matches:    {total}")
        self.stdout.write(
            f"Limit:      {limit if limit else 'ALL'}"
        )
        self.stdout.write("")

        collector = TournamentSeasonCollector()

        processed = 0
        complete = 0
        partial = 0
        event_backfilled = 0

        required = {
            RawMatchData.DataType.EVENT,
            RawMatchData.DataType.STATISTICS,
            RawMatchData.DataType.LINEUPS,
            RawMatchData.DataType.INCIDENTS,
        }

        for match in matches:

            existing = set(
                match.raw_data_items.values_list(
                    "data_type",
                    flat=True,
                )
            )

            if required.issubset(existing):
                complete += 1
                continue

            processed += 1

            # -----------------------------------------
            # EVENT can often be restored locally
            # from Match.raw_data without HTTP request.
            # -----------------------------------------

            if RawMatchData.DataType.EVENT not in existing:

                raw = match.raw_data or {}

                if isinstance(raw, dict):
                    event = raw.get("event", raw)

                    if (
                        isinstance(event, dict)
                        and event.get("id") == match.sofascore_id
                    ):
                        RawMatchData.objects.update_or_create(
                            match=match,
                            data_type=RawMatchData.DataType.EVENT,
                            defaults={
                                "data": {
                                    "event": event,
                                }
                            },
                        )

                        event_backfilled += 1

            # -----------------------------------------
            # Details
            # -----------------------------------------

            results = collector._collect_raw_data(
                match=match,
                event_id=match.sofascore_id,
            )

            self.stdout.write(
                f"{match.start_timestamp.date()} | "
                f"{match.home_team.name} - "
                f"{match.away_team.name} | "
                f"{match.sofascore_id} | "
                f"{results}"
            )

            bad_statuses = {
                "forbidden",
                "paused",
                "request_error",
            }

            if any(
                status in bad_statuses
                for status in results.values()
            ):
                partial += 1

            # Если получили устойчивый 403,
            # дальше сеть не мучаем.
            if collector.details_paused:
                self.stdout.write("")
                self.stdout.write(
                    self.style.WARNING(
                        "Detail requests paused after 403."
                    )
                )
                break

        self.stdout.write("")
        self.stdout.write("=" * 60)
        self.stdout.write("RAW COLLECTION FINISHED")
        self.stdout.write("=" * 60)
        self.stdout.write(f"Already complete: {complete}")
        self.stdout.write(f"Processed:        {processed}")
        self.stdout.write(f"EVENT backfilled: {event_backfilled}")
        self.stdout.write(f"Partial:          {partial}")
        self.stdout.write(
            f"HTTP requests:    {collector.client.request_count}"
        )