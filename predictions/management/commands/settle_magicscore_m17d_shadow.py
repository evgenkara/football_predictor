from django.core.management.base import BaseCommand

from predictions.services.model_arena.m17d_goal_market_router_shadow import (
    settle_candidates,
)


class Command(BaseCommand):
    help = "Settle M17D router profiles from frozen M16D score settlements."

    def handle(
        self,
        *args,
        **options,
    ):
        result = (
            settle_candidates()
        )

        self.stdout.write(
            "MAGICSCORE M17D PROSPECTIVE SETTLE"
        )

        self.stdout.write(
            f"Candidates: {result['candidates']}"
        )

        self.stdout.write(
            f"New settlements: {result['new']}"
        )

        self.stdout.write(
            f"Settled total: {result['settled']}"
        )

        self.stdout.write(
            f"Pending: {result['pending']}"
        )
