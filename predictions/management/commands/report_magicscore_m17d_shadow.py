from django.core.management.base import BaseCommand

from predictions.services.model_arena.m17d_goal_market_router_shadow import (
    write_report,
)


class Command(BaseCommand):
    help = "Report frozen prospective M17D goal-market router evidence."

    def handle(
        self,
        *args,
        **options,
    ):
        _, text = (
            write_report()
        )

        self.stdout.write(
            text.rstrip()
        )
