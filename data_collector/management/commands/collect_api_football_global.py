from datetime import (
    date,
    datetime,
    timedelta,
    timezone as dt_timezone,
)

from django.core.management.base import (
    BaseCommand,
    CommandError,
)

from data_collector.api_football.client import (
    ApiFootballClient,
)

from data_collector.api_football.global_collector import (
    GlobalApiFootballCollector,
)

from data_collector.models import (
    ApiFootballHistoricalCursor,
)


CURSOR_KEY = (
    "api_football_global_history_v1"
)


def parse_iso_date(
    value,
):
    try:
        return date.fromisoformat(
            value
        )
    except ValueError as exc:
        raise CommandError(
            f"Invalid date: {value}"
        ) from exc


def discover_archive_start(
    request_interval,
):

    client = ApiFootballClient(
        min_request_interval=(
            request_interval
        )
    )

    try:

        data = client.get(
            "leagues",
            {},
            use_cache=False,
        )

    finally:

        client.close()

    rows = (
        data.get("response")
        or []
    )

    starts = []

    league_count = len(
        rows
    )

    season_count = 0

    for row in rows:

        for season in (
            row.get("seasons")
            or []
        ):

            season_count += 1

            start = (
                season.get("start")
            )

            if start:

                try:

                    starts.append(
                        date.fromisoformat(
                            start
                        )
                    )

                    continue

                except ValueError:

                    pass

            year = (
                season.get("year")
            )

            if year:

                starts.append(
                    date(
                        int(year),
                        1,
                        1,
                    )
                )

    if not starts:

        raise CommandError(
            "Could not determine "
            "historical archive start "
            "from /leagues"
        )

    return (
        min(starts),
        {
            "inventory_leagues":
                league_count,

            "inventory_seasons":
                season_count,

            "archive_start_source":
                "/leagues seasons[].start",
        },
    )


class Command(BaseCommand):

    help = (
        "Global API-Football historical "
        "backfill with persistent cursor"
    )

    def add_arguments(
        self,
        parser,
    ):

        parser.add_argument(
            "--max-requests",
            type=int,
            default=6500,
        )

        parser.add_argument(
            "--request-interval",
            type=float,
            default=0.25,
        )

        parser.add_argument(
            "--start-date",
            default="auto",
            help=(
                "YYYY-MM-DD or auto "
                "(default: auto from /leagues)"
            ),
        )

        parser.add_argument(
            "--end-date",
            default=None,
            help=(
                "YYYY-MM-DD "
                "(default: yesterday UTC)"
            ),
        )

        parser.add_argument(
            "--cursor-key",
            default=CURSOR_KEY,
        )

        parser.add_argument(
            "--reset-cursor",
            action="store_true",
        )

    def handle(
        self,
        *args,
        **options,
    ):

        max_requests = (
            options[
                "max_requests"
            ]
        )

        interval = (
            options[
                "request_interval"
            ]
        )

        cursor_key = (
            options[
                "cursor_key"
            ]
        )

        if max_requests < 1:

            raise CommandError(
                "--max-requests must "
                "be >= 1"
            )

        if interval <= 0:

            raise CommandError(
                "--request-interval "
                "must be > 0"
            )

        if (
            options[
                "reset_cursor"
            ]
        ):

            ApiFootballHistoricalCursor.objects.filter(
                key=cursor_key
            ).delete()

            self.stdout.write(
                self.style.WARNING(
                    "Cursor reset. "
                    "Stored match/raw data "
                    "was NOT deleted."
                )
            )

        cursor = (
            ApiFootballHistoricalCursor.objects
            .filter(
                key=cursor_key
            )
            .first()
        )

        if cursor is None:

            end_option = (
                options[
                    "end_date"
                ]
            )

            if end_option:

                end_date = (
                    parse_iso_date(
                        end_option
                    )
                )

            else:

                today_utc = (
                    datetime.now(
                        dt_timezone.utc
                    ).date()
                )

                end_date = (
                    today_utc
                    -
                    timedelta(days=1)
                )

            start_option = (
                options[
                    "start_date"
                ]
            )

            metadata = {}

            if (
                start_option
                ==
                "auto"
            ):

                self.stdout.write(
                    "Discovering earliest "
                    "archive date from "
                    "/leagues..."
                )

                (
                    start_date,
                    metadata,
                ) = discover_archive_start(
                    request_interval=(
                        interval
                    )
                )

                self.stdout.write(
                    self.style.SUCCESS(
                        "Archive start: "
                        f"{start_date}"
                    )
                )

                self.stdout.write(
                    "Leagues: "
                    f"{metadata['inventory_leagues']}"
                )

                self.stdout.write(
                    "Season entries: "
                    f"{metadata['inventory_seasons']}"
                )

            else:

                start_date = (
                    parse_iso_date(
                        start_option
                    )
                )

            if (
                start_date
                >
                end_date
            ):

                raise CommandError(
                    "start_date is after "
                    "end_date"
                )

            cursor = (
                ApiFootballHistoricalCursor.objects.create(
                    key=cursor_key,

                    start_date=start_date,

                    end_date=end_date,

                    # Backwards:
                    # freshest historical data first.
                    next_date=end_date,

                    phase=(
                        ApiFootballHistoricalCursor
                        .Phase
                        .DISCOVERY
                    ),

                    metadata=metadata,
                )
            )

        self.stdout.write("")
        self.stdout.write(
            "=" * 100
        )

        self.stdout.write(
            "GLOBAL API-FOOTBALL "
            "HISTORICAL BACKFILL"
        )

        self.stdout.write(
            "=" * 100
        )

        self.stdout.write(
            f"Cursor:       "
            f"{cursor.key}"
        )

        self.stdout.write(
            f"Archive:      "
            f"{cursor.start_date} "
            f"-> "
            f"{cursor.end_date}"
        )

        self.stdout.write(
            f"Next date:    "
            f"{cursor.next_date}"
        )

        self.stdout.write(
            f"Phase:        "
            f"{cursor.phase}"
        )

        self.stdout.write(
            f"Max requests: "
            f"{max_requests}"
        )

        self.stdout.write(
            f"Interval:     "
            f"{interval:.3f}s"
        )

        self.stdout.write(
            "=" * 100
        )

        collector = (
            GlobalApiFootballCollector(
                cursor=cursor,

                max_requests=(
                    max_requests
                ),

                request_interval=(
                    interval
                ),

                logger=(
                    self.stdout.write
                ),
            )
        )

        result = (
            collector.run()
        )

        self.stdout.write("")
        self.stdout.write(
            "=" * 100
        )

        self.stdout.write(
            "RESULT"
        )

        self.stdout.write(
            "=" * 100
        )

        for key, value in (
            result.items()
        ):

            self.stdout.write(
                f"{key:30s} "
                f"{value}"
            )
