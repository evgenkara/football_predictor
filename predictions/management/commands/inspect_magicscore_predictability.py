import json

from django.core.management.base import (
    BaseCommand,
    CommandError,
)

from predictions.services.predictability_profile_builder import (
    build_predictability_profile,
)


class Command(BaseCommand):
    help = (
        "Inspect one real Magicscore "
        "PredictabilityProfile v0."
    )

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--snapshot-id",
            type=int,
            required=True,
        )

        parser.add_argument(
            "--decision-at",
            type=str,
            default=None,
        )

        parser.add_argument(
            "--json",
            action="store_true",
        )

    def handle(
        self,
        *args,
        **options,
    ):
        try:
            snapshot, profile = (
                build_predictability_profile(
                    snapshot_id=(
                        options[
                            "snapshot_id"
                        ]
                    ),
                    decision_at=(
                        options[
                            "decision_at"
                        ]
                    ),
                )
            )

        except Exception as exc:
            raise CommandError(
                str(exc)
            ) from exc

        payload = (
            profile.to_dict()
        )

        if options["json"]:

            envelope = {
                "snapshot_id":
                    snapshot.pk,

                "profile":
                    payload,
            }

            self.stdout.write(
                json.dumps(
                    envelope,
                    ensure_ascii=False,
                    indent=2,
                    sort_keys=True,
                )
            )

            return

        self.stdout.write(
            "=" * 104
        )

        self.stdout.write(
            "MAGICSCORE PREDICTABILITY PROFILE v0"
        )

        self.stdout.write(
            "=" * 104
        )

        self.stdout.write(
            "READ-ONLY / RESEARCH ONLY / "
            "NO PRODUCT ROUTING"
        )

        self.stdout.write("")

        self.stdout.write(
            f"snapshot_id: "
            f"{snapshot.pk}"
        )

        self.stdout.write(
            f"match_id: "
            f"{profile.match_id}"
        )

        self.stdout.write(
            f"market: "
            f"{profile.market.value}"
        )

        self.stdout.write(
            f"pick: "
            f"{profile.pick}"
        )

        self.stdout.write(
            f"decision_at: "
            f"{profile.decision_at}"
        )

        self.stdout.write("")

        self.stdout.write(
            "MODEL"
        )

        self.stdout.write(
            f"probability: "
            f"{profile.model.selected_probability}"
        )

        self.stdout.write(
            f"confidence: "
            f"{profile.model.confidence}"
        )

        self.stdout.write(
            f"margin: "
            f"{profile.model.margin}"
        )

        self.stdout.write("")

        self.stdout.write(
            "MARKET"
        )

        self.stdout.write(
            f"odds: "
            f"{profile.market_state.odds}"
        )

        self.stdout.write(
            "implied_probability: "
            f"{profile.market_state.implied_probability}"
        )

        self.stdout.write(
            "bookmaker_count: "
            f"{profile.market_state.bookmaker_count}"
        )

        self.stdout.write(
            "captured_at: "
            f"{profile.market_state.captured_at}"
        )

        self.stdout.write("")

        self.stdout.write(
            "SIGNALS"
        )

        for signal in profile.signals:

            self.stdout.write(
                f"{signal.name:<28} "
                f"{signal.availability.value:<12} "
                f"value={signal.value!s:<16} "
                f"source={signal.source_experiment} "
                f"reason={signal.reason}"
            )

        self.stdout.write("")

        self.stdout.write(
            "EVIDENCE"
        )

        for item in profile.evidence:

            self.stdout.write(
                f"{item.experiment_id:<8} "
                f"{item.availability.value:<12} "
                f"{item.maturity.value:<22} "
                f"screen="
                f"{item.permissions.selector_screening} "
                f"veto="
                f"{item.permissions.publication_veto} "
                f"route="
                f"{item.permissions.product_router} "
                f"publish="
                f"{item.permissions.product_publish}"
            )

            if item.reason:

                self.stdout.write(
                    f"  reason: "
                    f"{item.reason}"
                )

        self.stdout.write("")

        self.stdout.write(
            "DATA QUALITY"
        )

        self.stdout.write(
            "freshness_ok: "
            f"{profile.data_quality.freshness_ok}"
        )

        self.stdout.write(
            "market_depth_ok: "
            f"{profile.data_quality.market_depth_ok}"
        )

        self.stdout.write(
            "integrity_ok: "
            f"{profile.data_quality.integrity_ok}"
        )

        self.stdout.write(
            "missing_fields: "
            f"{list(profile.data_quality.missing_fields)}"
        )

        self.stdout.write(
            "warnings: "
            f"{list(profile.data_quality.warnings)}"
        )

        self.stdout.write("")

        self.stdout.write(
            "DECISION TRACE"
        )

        self.stdout.write(
            "disposition: "
            f"{profile.trace.disposition.value}"
        )

        self.stdout.write(
            "blocks: "
            f"{list(profile.trace.blocks)}"
        )

        self.stdout.write(
            "warnings: "
            f"{list(profile.trace.warnings)}"
        )

        self.stdout.write("")

        self.stdout.write(
            "No Telegram/product decision was changed."
        )
