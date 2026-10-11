from django.core.management.base import BaseCommand, CommandError
from predictions.services.model_arena.express_router_v12 import collect


class Command(BaseCommand):
    help = "Prospectively evaluate Pairwise v2 legs and build v1.2 disjoint parlays."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="No research ledger writes.")

    def handle(self, *args, **options):
        try:
            result = collect(dry_run=options["dry_run"])
        except Exception as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write("MAGICSCORE EXPRESS ROUTER v1.2 COLLECT")
        for key, value in result.items():
            self.stdout.write(f"{key}: {value}")
