from django.core.management.base import BaseCommand, CommandError

from predictions.services.frozen_1x2_protocol import FrozenProtocolError, verify_frozen_protocol


class Command(BaseCommand):
    help = 'Verify immutable HGB COMPACT V1 freeze; no DB, dataset reads, training or evaluation'
    requires_system_checks = []
    requires_migrations_checks = False

    def handle(self, *args, **options):
        try:
            manifest = verify_frozen_protocol()
        except FrozenProtocolError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(f"VERIFIED {manifest['protocol_id']} — {manifest['status']}; 2025 LOCKED")
