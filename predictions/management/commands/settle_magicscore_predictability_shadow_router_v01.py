from django.core.management.base import BaseCommand

from predictions.services.predictability_shadow_router_v01 import (
    settle_router,
)


class Command(BaseCommand):
    help = (
        "Settle selected prospective "
        "Predictability Shadow Router v0 candidates."
    )

    def handle(
        self,
        *args,
        **options,
    ):
        result = settle_router()

        self.stdout.write(
            "MAGICSCORE PREDICTABILITY "
            "SHADOW ROUTER v0.1 SETTLE"
        )

        for key, value in result.items():
            self.stdout.write(
                f"{key}: {value}"
            )
