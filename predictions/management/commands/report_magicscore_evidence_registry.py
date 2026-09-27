import json

from django.core.management.base import BaseCommand

from predictions.services.evidence_registry import (
    default_registry,
)


class Command(BaseCommand):
    help = (
        "Report Magicscore Evidence Registry v1 "
        "without changing experiment state."
    )

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--json",
            action="store_true",
            help=(
                "Print machine-readable registry snapshot."
            ),
        )

    def handle(
        self,
        *args,
        **options,
    ):
        registry = default_registry()

        if options["json"]:
            self.stdout.write(
                json.dumps(
                    registry.snapshot(),
                    ensure_ascii=False,
                    indent=2,
                    sort_keys=True,
                )
            )

            return

        self.stdout.write(
            "=" * 132
        )

        self.stdout.write(
            "MAGICSCORE EVIDENCE REGISTRY v1"
        )

        self.stdout.write(
            "=" * 132
        )

        self.stdout.write(
            "READ-ONLY CONTROL PLANE / "
            "NO AUTO PROMOTION / "
            "NO PRODUCT PERMISSION INFERENCE"
        )

        self.stdout.write("")

        header = (
            f"{'ID':<28} "
            f"{'MARKET':<13} "
            f"{'ROLE':<22} "
            f"{'STATUS':<22} "
            f"{'CAND':>6} "
            f"{'SETT':>6} "
            f"{'NEXT':>6} "
            f"{'SCREEN':>7} "
            f"{'VETO':>5} "
            f"{'ROUTE':>6} "
            f"{'PUBLISH':>7}"
        )

        self.stdout.write(
            header
        )

        self.stdout.write(
            "-" * 132
        )

        for registration in (
            registry.registrations()
        ):
            state = registry.runtime(
                registration.experiment_id
            )

            permissions = (
                registration.permissions
            )

            self.stdout.write(
                f"{registration.experiment_id:<28} "
                f"{registration.market.value:<13} "
                f"{registration.role.value:<22} "
                f"{registration.scientific_status.value:<22} "
                f"{str(state.candidate_n):>6} "
                f"{str(state.settlement_n):>6} "
                f"{str(state.next_checkpoint):>6} "
                f"{str(permissions.selector_screening):>7} "
                f"{str(permissions.publication_veto):>5} "
                f"{str(permissions.product_router):>6} "
                f"{str(permissions.product_publish):>7}"
            )

        self.stdout.write("")
        self.stdout.write(
            "CONTRACT HASHES"
        )

        for registration in (
            registry.registrations()
        ):
            state = registry.runtime(
                registration.experiment_id
            )

            self.stdout.write(
                f"{registration.experiment_id:<28} "
                f"{state.contract_hash or 'N/A'} "
                f"[{state.contract_hash_origin or 'N/A'}]"
            )

        self.stdout.write("")
        self.stdout.write(
            "SCIENTIFIC GUARD"
        )

        self.stdout.write(
            "- N/checkpoints never change maturity automatically."
        )

        self.stdout.write(
            "- maturity never grants product permissions automatically."
        )

        self.stdout.write(
            "- publication_veto/product_router/product_publish "
            "are explicit permissions."
        )
