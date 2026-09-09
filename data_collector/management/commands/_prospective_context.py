from django.core.management.base import (
    BaseCommand,
    CommandError,
)

from data_collector.api_football.prospective import (
    ProspectiveContextCollector,
)


class ProspectiveContextCommand(BaseCommand):
    kind = None
    title = None

    def add_arguments(self, parser):
        parser.add_argument(
            "--hours-min",
            type=float,
            default=6.0,
        )
        parser.add_argument(
            "--hours-max",
            type=float,
            default=30.0,
        )
        parser.add_argument(
            "--max-requests",
            type=int,
            default=1200,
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

    def handle(self, *args, **options):
        self._validate(options)

        collector = ProspectiveContextCollector(
            kind=self.kind,
            hours_min=options["hours_min"],
            hours_max=options["hours_max"],
            max_requests=options["max_requests"],
            request_interval=options["request_interval"],
            daily_reserve=options["daily_reserve"],
            logger=self.stdout.write,
            error_logger=self.stderr.write,
        )
        self._prepare_collector(collector)
        result = collector.run()
        self._write_result(result)

    def _prepare_collector(self, collector):
        pass

    @staticmethod
    def _validate(options):
        if options["hours_min"] < 0:
            raise CommandError("--hours-min must be >= 0")
        if options["hours_max"] < options["hours_min"]:
            raise CommandError(
                "--hours-max must be >= --hours-min"
            )
        if options["max_requests"] < 1:
            raise CommandError("--max-requests must be >= 1")
        if options["request_interval"] <= 0:
            raise CommandError("--request-interval must be > 0")
        if options["daily_reserve"] < 0:
            raise CommandError("--daily-reserve must be >= 0")

    def _write_result(self, result):
        self.stdout.write("")
        self.stdout.write("=" * 100)
        self.stdout.write(self.title)
        self.stdout.write("=" * 100)

        rows = [
            ("Candidates", result["candidates"]),
            ("Created", result["created"]),
            ("Available", result["available"]),
            ("Empty", result["empty"]),
            ("Existing skipped", result["existing_skipped"]),
            ("Coverage skipped", result["coverage_skipped"]),
            ("Failed", result["failed"]),
            ("API requests", result["api_requests"]),
            ("Daily remaining", result["daily_remaining"]),
            ("Daily reserve", result["daily_reserve"]),
            ("Stop reason", result["stop_reason"]),
            ("Snapshots total", result["snapshots_total"]),
            ("Available total", result["available_total"]),
        ]

        if self.kind == "odds":
            rows.extend(
                (key.replace("_", " ").capitalize(), result.get(key, 0))
                for key in (
                    "retry_candidates", "retry_attempted", "retry_promoted",
                    "retry_still_empty", "successful_existing_skipped",
                )
            )
            rows.extend([
                (
                    "Bookmakers captured",
                    result["bookmakers_captured"],
                ),
                (
                    "Bet blocks captured",
                    result["bet_blocks_captured"],
                ),
            ])

        for label, value in rows:
            self.stdout.write(f"{label + ':':24s}{value}")
