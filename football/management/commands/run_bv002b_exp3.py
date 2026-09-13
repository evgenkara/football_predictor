"""Reserved fail-closed entry point for the future one-time historical test."""
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument("--authorize-historical-test", action="store_true")

    def handle(self, *args, **options):
        if not options["authorize_historical_test"]:
            raise CommandError("Refusing HISTORICAL_TEST access: exact authorization flag required")
        raise CommandError(
            "EXP3 authorization path is reserved but not activated; a dedicated task must "
            "implement the committed EXP2R1 protocol")
