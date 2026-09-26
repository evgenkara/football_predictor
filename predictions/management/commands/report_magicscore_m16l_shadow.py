from django.core.management.base import BaseCommand

from predictions.services.model_arena.m16l_temporal_movement_shadow import (
    write_report,
)


class Command(BaseCommand):
    help = "Write and print the M16L prospective shadow report."

    def handle(self, *args, **options):
        _, text = write_report()
        self.stdout.write(text)
