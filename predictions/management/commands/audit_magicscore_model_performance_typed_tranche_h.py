import json

from django.core.management.base import BaseCommand

from predictions.services.full_model_audit_performance_typed_tranche_h import (
    TRANCHE_H_IDS,
    build_tranche_h_audit,
    text_report,
    write_tranche_h_report,
)


class Command(BaseCommand):
    help = "Full Model Audit Pass B.2 Tranche H — M17 V1/V2 meta-controller adapters."

    def add_arguments(self, parser):
        parser.add_argument("--json", action="store_true")
        parser.add_argument("--no-write", action="store_true")
        parser.add_argument("--fail-on-tranche-h-backlog", action="store_true")

    def handle(self, *args, **options):
        payload = build_tranche_h_audit()
        paths = None
        if not options["no_write"]:
            paths = write_tranche_h_report(payload)
        if options["json"]:
            self.stdout.write(
                json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
            )
        else:
            self.stdout.write(text_report(payload).rstrip())
            if paths:
                self.stdout.write("")
                self.stdout.write("AUDIT ARTIFACTS")
                self.stdout.write(f"JSON: {paths[0]}")
                self.stdout.write(f"TEXT: {paths[1]}")
                self.stdout.write(f"BACKLOG: {paths[2]}")
        if options["fail_on_tranche_h_backlog"]:
            resolved = set(payload["tranche_h_contract"]["resolved_units"])
            if resolved != TRANCHE_H_IDS:
                raise SystemExit(2)
