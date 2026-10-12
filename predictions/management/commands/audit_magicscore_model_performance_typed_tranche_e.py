import json

from django.core.management.base import BaseCommand

from predictions.services.full_model_audit_performance_typed_tranche_e import (
    TRANCHE_E_IDS,
    build_tranche_e_audit,
    text_report,
    write_tranche_e_report,
)


class Command(BaseCommand):
    help = (
        "Full Model Audit Pass B.2 Tranche E — "
        "historical coherent-totals probability adapters."
    )

    def add_arguments(self, parser):
        parser.add_argument("--json", action="store_true")
        parser.add_argument("--no-write", action="store_true")
        parser.add_argument(
            "--fail-on-tranche-e-backlog",
            action="store_true",
        )

    def handle(self, *args, **options):
        payload = build_tranche_e_audit()
        paths = None
        if not options["no_write"]:
            paths = write_tranche_e_report(payload)

        if options["json"]:
            self.stdout.write(
                json.dumps(
                    payload,
                    ensure_ascii=False,
                    indent=2,
                    sort_keys=True,
                )
            )
        else:
            self.stdout.write(text_report(payload).rstrip())
            if paths:
                self.stdout.write("")
                self.stdout.write("AUDIT ARTIFACTS")
                self.stdout.write(f"JSON: {paths[0]}")
                self.stdout.write(f"TEXT: {paths[1]}")
                self.stdout.write(f"BACKLOG: {paths[2]}")

        if options["fail_on_tranche_e_backlog"]:
            resolved = set(payload["tranche_e_contract"]["resolved_units"])
            if resolved != TRANCHE_E_IDS:
                raise SystemExit(2)
