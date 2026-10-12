from datetime import timedelta
from zoneinfo import ZoneInfo

from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.utils import timezone


PROM_TZ = ZoneInfo(
    "America/Argentina/Buenos_Aires"
)


class Command(BaseCommand):
    help = (
        "Run one production Promiedos Foundation cycle."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--max-requests",
            type=int,
            default=30,
        )

        parser.add_argument(
            "--sleep",
            type=float,
            default=1.0,
        )

    def handle(self, *args, **opts):
        today = (
            timezone.now()
            .astimezone(PROM_TZ)
            .date()
        )

        yesterday = (
            today
            - timedelta(days=1)
        )

        self.stdout.write(
            "=" * 100
        )

        self.stdout.write(
            "PROMIEDOS FOUNDATION CYCLE"
        )

        self.stdout.write(
            f"provider today: {today}"
        )

        self.stdout.write(
            f"provider yesterday: {yesterday}"
        )

        self.stdout.write(
            "=" * 100
        )

        # Refresh fixture/result state for both dates.
        for day in (
            yesterday,
            today,
        ):
            self.stdout.write(
                f"\nFIXTURES {day}"
            )

            call_command(
                "collect_promiedos",
                date=day.isoformat(),
            )

        # Yesterday should normally be fully settled.
        # Today may already contain finished matches.
        for day in (
            yesterday,
            today,
        ):
            self.stdout.write(
                f"\nGAMECENTER {day}"
            )

            call_command(
                "collect_promiedos_gamecenter",
                date=day.isoformat(),
                max_requests=opts[
                    "max_requests"
                ],
                sleep=opts["sleep"],
            )

        self.stdout.write(
            self.style.SUCCESS(
                "\nPROMIEDOS CYCLE COMPLETE"
            )
        )
