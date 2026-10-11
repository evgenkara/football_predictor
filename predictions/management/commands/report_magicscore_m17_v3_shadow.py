from django.core.management.base import BaseCommand, CommandError

from predictions.services.model_arena.m17_v3_predictability_shadow import (
    render_report,
    write_report,
)


class Command(BaseCommand):
    help = "Report frozen M17-v3 predictability shadow."

    def handle(self, *args, **options):
        try:
            report = write_report()
        except Exception as exc:
            raise CommandError(
                f"M17-v3 report failed: {exc}"
            ) from exc

        self.stdout.write(
            render_report(report)
        )
