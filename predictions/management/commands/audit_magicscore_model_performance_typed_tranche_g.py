import json

from django.core.management.base import BaseCommand

from predictions.services.full_model_audit_performance_typed_tranche_g import (
    TRANCHE_G_IDS,
    build_tranche_g_audit,
    text_report,
    write_tranche_g_report,
)


class Command(BaseCommand):
    help = "Full Model Audit Pass B.2 Tranche G — M16E/M16F structural goal-model adapters."

    def add_arguments(self, parser):
        parser.add_argument("--json", action="store_true")
        parser.add_argument("--no-write", action="store_true")
        parser.add_argument("--fail-on-tranche-g-backlog", action="store_true")

    def handle(self, *args, **options):
        payload = build_tranche_g_audit()
        paths = None
        if not options["no_write"]:
            paths = write_tranche_g_report(payload)
        if options["json"]:
            self.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
        else:
            self.stdout.write(text_report(payload).rstrip())
            if paths:
                self.stdout.write("")
                self.stdout.write("AUDIT ARTIFACTS")
                self.stdout.write(f"JSON: {paths[0]}")
                self.stdout.write(f"TEXT: {paths[1]}")
                self.stdout.write(f"BACKLOG: {paths[2]}")
        if options["fail_on_tranche_g_backlog"]:
            resolved = set(payload["tranche_g_contract"]["resolved_units"])
            if resolved != TRANCHE_G_IDS:
                raise SystemExit(2)
