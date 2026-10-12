from django.core.management.base import (
    BaseCommand,
    CommandError,
)

from predictions.services.model_arena.value_router_v1_shadow import (
    settle,
)


class Command(BaseCommand):
    help = "Settle Value Router v1 prospective decisions."

    def handle(self, *args, **options):
        try:
            result = settle()
        except Exception as exc:
            raise CommandError(str(exc)) from exc

        self.stdout.write(
            "MAGICSCORE VALUE ROUTER v1 SETTLE"
        )

        for key, value in result.items():
            self.stdout.write(
                f"{key}: {value}"
            )
