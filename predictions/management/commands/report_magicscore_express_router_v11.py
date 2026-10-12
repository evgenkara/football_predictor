from django.core.management.base import BaseCommand, CommandError
from predictions.services.model_arena.express_router_v11 import report


class Command(BaseCommand):
    help = "Show prospective v1.1 shadow and descriptive v1 comparison."

    def handle(self, *args, **options):
        try:
            _, result = report()
        except Exception as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(result)
