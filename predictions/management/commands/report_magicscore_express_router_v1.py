from django.core.management.base import BaseCommand, CommandError

from predictions.services.model_arena.express_router_v1_shadow import report


class Command(BaseCommand):
    help = "Report Express Router v1 prospective evidence."

    def handle(self, *args, **options):
        try:
            _, text = report()
        except Exception as exc:
            raise CommandError(str(exc)) from exc

        self.stdout.write(text)
