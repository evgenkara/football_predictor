import json

from django.core.management.base import BaseCommand

from predictions.services.full_model_audit_performance_typed import (
    build_typed_performance_audit,
    text_report,
    write_typed_report,
)


class Command(BaseCommand):
    help = (
        "Full Model Audit Pass B.2 — "
        "typed performance adapters."
    )

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--json",
            action="store_true",
        )

        parser.add_argument(
            "--no-write",
            action="store_true",
        )

    def handle(
        self,
        *args,
        **options,
    ):
        payload = (
            build_typed_performance_audit()
        )

        paths = None

        if not options[
            "no_write"
        ]:
            paths = (
                write_typed_report(
                    payload
                )
            )

        if options[
            "json"
        ]:
            self.stdout.write(
                json.dumps(
                    payload,
                    ensure_ascii=False,
                    indent=2,
                    sort_keys=True,
                )
            )

        else:
            self.stdout.write(
                text_report(
                    payload
                ).rstrip()
            )

            if paths:
                self.stdout.write("")
                self.stdout.write(
                    "AUDIT ARTIFACTS"
                )
                self.stdout.write(
                    f"JSON: {paths[0]}"
                )
                self.stdout.write(
                    f"TEXT: {paths[1]}"
                )
                self.stdout.write(
                    f"BACKLOG: {paths[2]}"
                )
