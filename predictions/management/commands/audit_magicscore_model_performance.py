import json

from django.core.management.base import BaseCommand

from predictions.services.full_model_audit_performance import (
    build_performance_audit,
    text_report,
    write_performance_report,
)


class Command(BaseCommand):
    help = (
        "MAGICSCORE FULL MODEL AUDIT v1 — "
        "Pass B Evidence & Performance Audit."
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

        parser.add_argument(
            "--fail-on-adapter-backlog",
            action="store_true",
        )

    def handle(
        self,
        *args,
        **options,
    ):
        payload = (
            build_performance_audit()
        )

        paths = None

        if not options[
            "no_write"
        ]:
            paths = (
                write_performance_report(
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
                    f"PERFORMANCE JSON: {paths[0]}"
                )

                self.stdout.write(
                    f"PERFORMANCE TEXT: {paths[1]}"
                )

                self.stdout.write(
                    f"ADAPTER BACKLOG: {paths[2]}"
                )

        if options[
            "fail_on_adapter_backlog"
        ]:

            backlog = payload[
                "adapter_backlog"
            ]

            if (
                backlog[
                    "needs_adapter"
                ]
                or backlog[
                    "no_evidence_found"
                ]
            ):
                raise SystemExit(
                    2
                )
