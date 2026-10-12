import json

from django.core.management.base import BaseCommand

from predictions.services.full_model_audit import (
    build_inventory,
    text_report,
    write_report,
)


class Command(BaseCommand):
    help = (
        "MAGICSCORE FULL MODEL AUDIT v1.1 — "
        "Canonical Experiment Catalog."
    )

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--json",
            action="store_true",
            help="Print complete machine-readable inventory.",
        )

        parser.add_argument(
            "--canonical-json",
            action="store_true",
            help="Print canonical catalog only.",
        )

        parser.add_argument(
            "--no-write",
            action="store_true",
            help="Do not write audit artifacts.",
        )

        parser.add_argument(
            "--fail-on-warnings",
            action="store_true",
            help="Exit non-zero when canonical warnings exist.",
        )

    def handle(
        self,
        *args,
        **options,
    ):
        payload = build_inventory()

        paths = None

        if not options[
            "no_write"
        ]:
            paths = write_report(
                payload
            )

        if options[
            "canonical_json"
        ]:

            canonical = {
                "schema_version":
                    payload[
                        "schema_version"
                    ],

                "audit_version":
                    payload[
                        "audit_version"
                    ],

                "generated_at":
                    payload[
                        "generated_at"
                    ],

                "git":
                    payload[
                        "git"
                    ],

                "summary":
                    payload[
                        "canonical_catalog_summary"
                    ],

                "canonical_catalog":
                    payload[
                        "canonical_catalog"
                    ],

                "canonical_express_family":
                    payload[
                        "canonical_express_family"
                    ],

                "warnings":
                    payload[
                        "warnings"
                    ],
            }

            self.stdout.write(
                json.dumps(
                    canonical,
                    ensure_ascii=False,
                    indent=2,
                    sort_keys=True,
                )
            )

        elif options[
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

                (
                    inventory_json,
                    inventory_text,
                    catalog_json,
                    catalog_text,
                ) = paths

                self.stdout.write("")
                self.stdout.write(
                    "AUDIT ARTIFACTS"
                )

                self.stdout.write(
                    f"INVENTORY JSON: {inventory_json}"
                )

                self.stdout.write(
                    f"INVENTORY TEXT: {inventory_text}"
                )

                self.stdout.write(
                    f"CATALOG JSON: {catalog_json}"
                )

                self.stdout.write(
                    f"CATALOG TEXT: {catalog_text}"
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
