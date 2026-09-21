"""Collect immutable M20 T24/T6/T1 market observations."""

import json

from django.core.management.base import (
    BaseCommand,
)

from data_collector.api_football.m20_odds import (
    collect_due_captures,
)


class Command(BaseCommand):
    help = (
        "Capture research-only immutable "
        "M20_T24/M20_T6/M20_T1 odds snapshots."
    )

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--max-requests",
            type=int,
            default=100,
        )

        parser.add_argument(
            "--request-interval",
            type=float,
            default=0.35,
        )

        parser.add_argument(
            "--daily-reserve",
            type=int,
            default=500,
        )

        parser.add_argument(
            "--dry-run",
            action="store_true",
        )

    def handle(
        self,
        *args,
        **options,
    ):
        result = collect_due_captures(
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
            daily_reserve=(
                options[
                    "daily_reserve"
                ]
            ),
            dry_run=(
                options[
                    "dry_run"
                ]
            ),
            logger=(
                self.stdout.write
            ),
        )

        self.stdout.write(
            "=" * 100
        )

        self.stdout.write(
            "MAGICSCORE M20 "
            "MULTI-HORIZON ODDS"
        )

        self.stdout.write(
            "=" * 100
        )

        self.stdout.write(
            json.dumps(
                result,
                indent=2,
                sort_keys=True,
            )
        )
