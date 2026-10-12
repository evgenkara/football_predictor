from django.core.management.base import BaseCommand

from predictions.services.predictability_shadow_router_v01 import (
    collect_router,
)


class Command(BaseCommand):
    help = (
        "Evaluate current qualified 1X2 candidates "
        "through frozen Predictability Shadow Router v0."
    )

    def handle(
        self,
        *args,
        **options,
    ):
        result = collect_router()

        self.stdout.write(
            "MAGICSCORE PREDICTABILITY "
            "SHADOW ROUTER v0.1 COLLECT"
        )

        for key, value in result.items():
            self.stdout.write(
                f"{key}: {value}"
            )
