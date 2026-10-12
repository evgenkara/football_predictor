from django.core.management.base import BaseCommand

from predictions.services.model_arena.m17d_goal_market_router_shadow import (
    collect_candidates,
)


class Command(BaseCommand):
    help = "Collect append-only M17D goal-market router decisions."

    def handle(
        self,
        *args,
        **options,
    ):
        result = (
            collect_candidates()
        )

        self.stdout.write(
            "MAGICSCORE M17D PROSPECTIVE COLLECT"
        )

        self.stdout.write(
            f"New profiles: {result['new']}"
        )

        self.stdout.write(
            f"Profile total: {result['total']}"
        )

        self.stdout.write(
            f"Routes: {result['routes']}"
        )

        self.stdout.write(
            f"Reasons: {result['reasons']}"
        )
