from datetime import (
    datetime,
    timedelta,
    timezone as dt_timezone,
)

from data_collector.api_football.quota import QuotaPaused

from django.core.management.base import (
    BaseCommand,
)

from django.db import transaction

from data_collector.api_football.global_collector import (
    GlobalApiFootballCollector,
    FINISHED_STATUSES,
    HistoricalBackfillPaused,
)


class Command(BaseCommand):

    help = (
        "Discover recent global fixtures and "
        "download details for finished matches."
    )

    def add_arguments(
        self,
        parser,
    ):

        parser.add_argument(
            "--days-back",
            type=int,
            default=2,
        )

        parser.add_argument(
            "--days-forward",
            type=int,
            default=2,
        )

        parser.add_argument(
            "--max-requests",
            type=int,
            default=400,
        )

        parser.add_argument(
            "--request-interval",
            type=float,
            default=0.25,
        )

    def handle(
        self,
        *args,
        **options,
    ):

        today = datetime.now(
            dt_timezone.utc
        ).date()

        collector = (
            GlobalApiFootballCollector(
                cursor=None,
                max_requests=(
                    options[
                        "max_requests"
                    ]
                ),
                request_interval=(
                    options[
                        "request_interval"
                    ]
                ),
                daily_reserve=500,
                logger=self.stdout.write,
            )
        )

        discovered = 0
        detailed = 0

        try:

            for delta in range(
                -options["days_back"],
                options["days_forward"] + 1,
            ):

                if not collector.quota_available():
                    break

                day = (
                    today
                    + timedelta(
                        days=delta
                    )
                )

                self.stdout.write("")
                self.stdout.write(
                    f"RECENT {day}"
                )

                data = (
                    collector._request(
                        "fixtures",
                        {
                            "date":
                                day.isoformat(),

                            "timezone":
                                "UTC",
                        },
                        use_cache=False,
                    )
                )

                rows = (
                    data.get("response")
                    or []
                )

                finished_ids = []

                with transaction.atomic():

                    for row in rows:

                        fixture_id = (
                            collector
                            ._upsert_fixture(
                                row
                            )
                        )

                        discovered += 1

                        short_status = (
                            row.get(
                                "fixture",
                                {}
                            )
                            .get(
                                "status",
                                {}
                            )
                            .get("short")
                        )

                        if (
                            short_status
                            in FINISHED_STATUSES
                        ):
                            finished_ids.append(
                                fixture_id
                            )

                pending = (
                    collector
                    ._pending_fixture_ids(
                        finished_ids
                    )
                )

                for offset in range(
                    0,
                    len(pending),
                    collector.BATCH_SIZE,
                ):

                    if not collector.quota_available():
                        break

                    batch = pending[
                        offset:
                        offset
                        + collector.BATCH_SIZE
                    ]

                    detail = (
                        collector._request(
                            "fixtures",
                            {
                                "ids":
                                    "-".join(
                                        batch
                                    )
                            },
                            use_cache=False,
                        )
                    )

                    detailed += (
                        collector
                        ._store_detail_batch(
                            requested_ids=batch,
                            data=detail,
                        )
                    )

        except (HistoricalBackfillPaused, QuotaPaused):

            # The retry-level guard can stop between
            # attempts after fresh quota headers arrive.
            # This is an expected, restartable pause.
            pass

        finally:

            requests = (
                collector.client
                .request_count
            )

            remaining = getattr(
                collector.client,
                "daily_remaining",
                None,
            )

            collector.client.close()

        self.stdout.write("")
        self.stdout.write(
            "=" * 100
        )

        self.stdout.write(
            "RECENT SYNC RESULT"
        )

        self.stdout.write(
            "=" * 100
        )

        self.stdout.write(
            f"Discovered/upserted: {discovered}"
        )

        self.stdout.write(
            f"Detailed saved:      {detailed}"
        )

        self.stdout.write(
            f"Requests:            {requests}"
        )

        self.stdout.write(
            f"Daily remaining:     {remaining}"
        )
