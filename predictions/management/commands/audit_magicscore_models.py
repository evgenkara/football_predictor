import json

from django.core.management.base import BaseCommand

from predictions.services.full_model_audit import (
    build_inventory,
    text_report,
    write_report,
)


class Command(BaseCommand):
    help = (
        "MAGICSCORE FULL MODEL AUDIT v1 — "
        "Pass A Inventory & Contract Audit."
    )

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--json",
            action="store_true",
            help=(
                "Print machine-readable JSON."
            ),
        )

        parser.add_argument(
            "--no-write",
            action="store_true",
            help=(
                "Do not write audit artifacts."
            ),
        )

        parser.add_argument(
            "--fail-on-warnings",
            action="store_true",
            help=(
                "Exit non-zero when warnings exist."
            ),
        )

    def handle(
        self,
        *args,
        **options,
    ):
        payload = build_inventory()

        if not options[
            "no_write"
        ]:
            json_path, text_path = (
                write_report(
                    payload
                )
            )

        else:
            json_path = None
            text_path = None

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

            if json_path is not None:

                self.stdout.write("")
                self.stdout.write(
                    "AUDIT ARTIFACTS"
                )

                self.stdout.write(
                    f"JSON: {json_path}"
                )

                self.stdout.write(
                    f"TEXT: {text_path}"
                )

        if (
            options[
                "fail_on_warnings"
            ]
            and payload[
                "warnings"
            ]
        ):
            raise SystemExit(
                2
            )
