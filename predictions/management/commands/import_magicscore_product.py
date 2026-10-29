from django.core.management.base import BaseCommand

from predictions.services.product_sync import (
    import_product_payload,
    PREMATCH_ACK_LABEL,
    read_product_payload,
)


class Command(BaseCommand):
    help = "Import public Magicscore product data."

    def add_arguments(self, parser):
        parser.add_argument(
            "--input",
            required=True,
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
        )

    def handle(self, *args, **options):
        payload = read_product_payload(
            options["input"]
        )

        results = import_product_payload(
            payload,
            dry_run=options["dry_run"],
        )

        for label, result in results.items():
            self.stdout.write(
                f"{label}: "
                f"source={result['source']} "
                f"created={result['created']} "
                f"updated={result['updated']} "
                f"unchanged={result['unchanged']}"
            )

            if label == PREMATCH_ACK_LABEL:
                self.stdout.write(
                    "PREMATCH_T48_ACK "
                    f"schema={result['schema_version']} "
                    f"predictions={result['prediction_source']} "
                    f"injuries={result['injury_source']} "
                    f"result={result['status']}"
                )

        if options["dry_run"]:
            self.stdout.write(
                self.style.WARNING(
                    "DRY RUN — database rolled back"
                )
            )
        else:
            self.stdout.write(
                self.style.SUCCESS(
                    "Product import complete"
                )
            )
            self.stdout.write(
                "PRODUCT_SYNC_ACK "
                f"schema={payload['schema_version']} "
                f"kind={payload.get('kind', 'product_snapshot_v1')} "
                "result=success"
            )
