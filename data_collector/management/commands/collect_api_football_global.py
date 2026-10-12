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

from data_collector.api_football.global_collector import (
    GlobalApiFootballCollector,
    HistoricalBackfillPaused,
)

from data_collector.models import (
    ApiFootballHistoricalCursor,
)
from data_collector.api_football import archive_policy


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
    collector,
):
    data = collector._request(
        "leagues",
        {},
        use_cache=False,
    )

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
            "--daily-reserve",
            type=int,
            default=100,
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

        if archive_policy.BUDGET_MODE == 'LIVE_RESEARCH':
            if options['reset_cursor']:
                raise CommandError('LIVE/RESEARCH preserves the archive cursor; reset is disabled')
            cursor = ApiFootballHistoricalCursor.objects.filter(key=options['cursor_key']).first()
            blockers = archive_policy.completion_blockers(cursor)
            if blockers:
                raise CommandError('Backfill disabled in LIVE/RESEARCH: ' + ', '.join(blockers))
            # Exit before constructing a client or updating timestamps/counters.
            self.stdout.write('Historical archive: COMPLETE\nHistorical mode: REPAIR_ONLY\n'
                              'Backfill requests this run: 0\nStop reason: completed')
            return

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

        daily_reserve = (
            options[
                "daily_reserve"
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

        if daily_reserve < 0:

            raise CommandError(
                "--daily-reserve must "
                "be >= 0"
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

        collector = None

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

                collector = (
                    GlobalApiFootballCollector(
                        cursor=None,

                        max_requests=(
                            max_requests
                        ),

                        request_interval=(
                            interval
                        ),

                        daily_reserve=(
                            daily_reserve
                        ),

                        logger=(
                            self.stdout.write
                        ),
                    )
                )

                self.stdout.write(
                    "Discovering earliest "
                    "archive date from "
                    "/leagues..."
                )

                try:

                    (
                        start_date,
                        metadata,
                    ) = discover_archive_start(
                        collector=collector,
                    )

                except HistoricalBackfillPaused:

                    self._write_quota_result(
                        collector
                    )
                    collector.client.close()
                    return

                except Exception:

                    collector.client.close()
                    raise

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

                if collector is not None:
                    collector.client.close()

                raise CommandError(
                    "start_date is after "
                    "end_date"
                )

            try:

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

            except Exception:

                if collector is not None:
                    collector.client.close()
                raise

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
            f"Daily reserve: "
            f"{daily_reserve}"
        )

        self.stdout.write(
            f"Interval:     "
            f"{interval:.3f}s"
        )

        self.stdout.write(
            "=" * 100
        )

        if collector is None:

            collector = (
                GlobalApiFootballCollector(
                    cursor=cursor,

                    max_requests=(
                        max_requests
                    ),

                    request_interval=(
                        interval
                    ),

                    daily_reserve=(
                        daily_reserve
                    ),

                    logger=(
                        self.stdout.write
                    ),
                )
            )

        else:

            # Reuse the client that called /leagues so its
            # request count and latest quota headers remain
            # part of this same historical run.
            collector.cursor = cursor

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

        self.stdout.write(
            "API requests this run: "
            f"{result['requests_this_run']}"
        )

        if (
            result[
                "daily_remaining"
            ]
            is not None
        ):
            self.stdout.write(
                "Daily remaining: "
                f"{result['daily_remaining']}"
            )

        self.stdout.write(
            "Daily reserve: "
            f"{result['daily_reserve']}"
        )

        self.stdout.write(
            "Stop reason: "
            f"{result['stop_reason']}"
        )

        for key, value in (
            result.items()
        ):

            if key in {
                "requests_this_run",
                "daily_remaining",
                "daily_reserve",
                "stop_reason",
            }:
                continue

            self.stdout.write(
                f"{key:30s} "
                f"{value}"
            )

    def _write_quota_result(
        self,
        collector,
    ):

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
        self.stdout.write(
            "API requests this run: "
            f"{collector.client.request_count}"
        )

        remaining = getattr(
            collector.client,
            "daily_remaining",
            None,
        )

        if remaining is not None:
            self.stdout.write(
                "Daily remaining: "
                f"{remaining}"
            )

        self.stdout.write(
            "Daily reserve: "
            f"{collector.daily_reserve}"
        )
        self.stdout.write(
            "Stop reason: "
            f"{collector.stop_reason}"
        )
