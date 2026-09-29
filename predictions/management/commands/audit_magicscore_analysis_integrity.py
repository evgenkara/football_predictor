import json

from django.core.management.base import BaseCommand

from predictions.services.full_model_audit_integrity import (
    build_integrity_inventory,
    text_report,
    write_integrity_report,
)


class Command(BaseCommand):
    help = (
        "MAGICSCORE FULL MODEL AUDIT v1.3 — "
        "Analysis Unit Integrity Audit."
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
            "--fail-on-manual",
            action="store_true",
        )

    def handle(
        self,
        *args,
        **options,
    ):
        payload = (
            build_integrity_inventory()
        )

        paths = None

        if not options[
            "no_write"
        ]:
            paths = (
                write_integrity_report(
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
                "fail_on_manual"
            ]
            and payload[
                "summary"
            ][
                "manual_integrity_review"
            ]
            > 0
        ):
            raise SystemExit(
                2
            )
