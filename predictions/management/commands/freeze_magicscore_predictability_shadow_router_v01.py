from django.core.management.base import BaseCommand

from predictions.services.predictability_shadow_router_v01 import (
    freeze_router,
)


class Command(BaseCommand):
    help = (
        "Freeze prospective 1X2 "
        "Predictability Shadow Router v0."
    )

    def handle(
        self,
        *args,
        **options,
    ):
        freeze = freeze_router()

        self.stdout.write(
            "MAGICSCORE PREDICTABILITY "
            "SHADOW ROUTER v0.1 FREEZE"
        )

        self.stdout.write(
            f"Frozen at: "
            f"{freeze['frozen_at']}"
        )

        self.stdout.write(
            f"Source commit: "
            f"{freeze['source_commit']}"
        )

        self.stdout.write(
            f"M16G contract: "
            f"{freeze['m16g_contract']['contract_hash']}"
        )

        self.stdout.write(
            f"HC threshold: "
            f"{freeze['hc_threshold']}"
        )

        self.stdout.write(
            f"SHA256: "
            f"{freeze['sha256']}"
        )
