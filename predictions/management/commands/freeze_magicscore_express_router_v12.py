from django.core.management.base import BaseCommand, CommandError
from predictions.services.model_arena.express_router_v12 import freeze, FREEZE


class Command(BaseCommand):
    help = "One-time immutable prospective freeze for Express Router v1.2."

    def handle(self, *args, **options):
        try:
            payload = freeze()
        except Exception as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(f"EXPRESS V1.2 FROZEN: {FREEZE}")
        self.stdout.write(f"frozen_at: {payload['frozen_at']}")
        self.stdout.write("PROSPECTIVE SHADOW / NO PRODUCT USE")
