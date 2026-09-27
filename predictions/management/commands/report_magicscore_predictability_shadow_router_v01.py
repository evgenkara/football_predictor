from django.core.management.base import BaseCommand

from predictions.services.predictability_shadow_router_v01 import (
    build_report,
)


class Command(BaseCommand):
    help = (
        "Report frozen prospective "
        "Predictability Shadow Router v0."
    )

    def handle(
        self,
        *args,
        **options,
    ):
        _, text = build_report()

        self.stdout.write(
            text.rstrip()
        )
