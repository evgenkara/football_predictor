from django.core.management.base import BaseCommand, CommandError

from predictions.services.model_arena.express_router_v1_shadow import settle


class Command(BaseCommand):
    help = "Settle Express Router v1 prospective expresses."

    def handle(self, *args, **options):
        try:
            result = settle()
        except Exception as exc:
            raise CommandError(str(exc)) from exc

        self.stdout.write(
            "MAGICSCORE EXPRESS ROUTER v1 SETTLE"
        )

        for key, value in result.items():
            self.stdout.write(
                f"{key}: {value}"
            )
