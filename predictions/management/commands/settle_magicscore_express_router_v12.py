from django.core.management.base import BaseCommand, CommandError
from predictions.services.model_arena.express_router_v12 import settle


class Command(BaseCommand):
    help = "Settle Express Router v1.2 from Pairwise v2 outcomes."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="No research ledger writes.")

    def handle(self, *args, **options):
        try:
            result = settle(dry_run=options["dry_run"])
        except Exception as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write("MAGICSCORE EXPRESS ROUTER v1.2 SETTLE")
        for key, value in result.items():
            self.stdout.write(f"{key}: {value}")
