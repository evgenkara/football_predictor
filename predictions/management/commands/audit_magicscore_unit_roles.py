import json

from django.core.management.base import BaseCommand

from predictions.services.full_model_audit_roles import (
    build_role_audit,
    text_report,
    write_role_report,
)


class Command(BaseCommand):
    help = (
        "MAGICSCORE FULL MODEL AUDIT v1.4 — "
        "Unit Role & Duplicate Hardening."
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
            "--fail-on-role-backlog",
            action="store_true",
        )

    def handle(
        self,
        *args,
        **options,
    ):
        payload = (
            build_role_audit()
        )

        paths = None

        if not options[
            "no_write"
        ]:
            paths = (
                write_role_report(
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

        if (
            options[
                "fail_on_role_backlog"
            ]
            and payload[
                "summary"
            ][
                "role_classification_backlog"
            ]
            > 0
        ):
            raise SystemExit(
                2
            )
