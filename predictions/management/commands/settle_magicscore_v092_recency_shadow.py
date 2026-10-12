"""Settle only selected Recency A research snapshots from finished scores."""

from django.core.management import call_command
from django.core.management.base import BaseCommand

from predictions.services.magicscore_v092.predictor import RECENCY_SHADOW_VERSION


class Command(BaseCommand):
    help = "Settle pending Recency A research snapshots; safe to repeat"

    def handle(self, *args, **options):
        # The generic v0.9.1 settlement command is explicitly version scoped;
        # reusing its finished/void logic does not read or change baseline rows.
        call_command("settle_magicscore_v091", model_version=RECENCY_SHADOW_VERSION,
                     stdout=self.stdout)
