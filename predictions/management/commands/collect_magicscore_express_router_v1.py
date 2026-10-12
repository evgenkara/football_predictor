from django.core.management.base import BaseCommand, CommandError

from predictions.services.model_arena.express_router_v1_shadow import collect


class Command(BaseCommand):
    help = "Collect Express Router v1 prospective legs/expresses."

    def handle(self, *args, **options):
        try:
            result = collect()
        except Exception as exc:
            raise CommandError(str(exc)) from exc

        self.stdout.write(
            "MAGICSCORE EXPRESS ROUTER v1 COLLECT"
        )

        for key, value in result.items():
            self.stdout.write(
                f"{key}: {value}"
            )
