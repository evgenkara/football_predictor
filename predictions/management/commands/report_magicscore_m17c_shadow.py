from django.core.management.base import BaseCommand

from predictions.services.model_arena.m17c_btts_decisiveness_shadow import (
    CHECKPOINTS,
    GATES,
    ROOT,
    SETTLEMENTS,
    checkpoint_prefix,
    checked_candidates,
    evaluate_rows,
    read_jsonl,
    checked_settlements,
)


def fmt(value):
    if value is None:
        return "n/a"

    return f"{value:.6f}"


class Command(BaseCommand):
    help = "Report M17C BTTS decisiveness prospective evidence."

    def handle(
        self,
        *args,
        **options,
    ):
        candidates, freeze, digest = (
            checked_candidates()
        )

        settlements, temporal_quarantine = checked_settlements(
            candidates=candidates,
            freeze=freeze,
            digest=digest,
            return_quarantine=True,
        )

        settlements_by_match = {
            int(
                row[
                    "match_id"
                ]
            ): row
            for row in settlements
        }

        all_joined = []

        for candidate in candidates:
            settlement = settlements_by_match.get(
                int(
                    candidate[
                        "match_id"
                    ]
                )
            )

            if settlement is None:
                continue

            all_joined.append({
                **candidate,
                "hit": bool(
                    settlement[
                        "hit"
                    ]
                ),
            })

        metrics = evaluate_rows(
            all_joined
        )

        self.stdout.write(
            "=" * 96
        )

        self.stdout.write(
            "MAGICSCORE M17C BTTS MODEL-DECISIVENESS SHADOW v1"
        )

        self.stdout.write(
            "=" * 96
        )

        self.stdout.write(
            ""
        )

        self.stdout.write(
            "PRIMARY: 1 - |P_M13U(YES) - P_M13U(NO)|"
        )

        self.stdout.write(
            "PROSPECTIVE ONLY / NO THRESHOLD / "
            "NO PRODUCT USE / NO AUTO PROMOTION"
        )

        self.stdout.write(
            ""
        )

        self.stdout.write(
            f"Freeze: {freeze['frozen_at']}"
        )

        self.stdout.write(
            f"SHA256: {digest}"
        )

        self.stdout.write(
            f"Source commit: {freeze['source_commit']}"
        )

        self.stdout.write(
            ""
        )

        self.stdout.write(
            "COUNTS"
        )

        self.stdout.write(
            f"Candidates: {len(candidates)}"
        )

        self.stdout.write(
            f"Settled: {len(settlements)}"
        )

        self.stdout.write(
            f"Pending: {len(candidates)-len(settlements)-len(temporal_quarantine)}"
        )
        self.stdout.write(
            f"TEMPORAL_INVALID excluded: {len(temporal_quarantine)}"
        )
        if temporal_quarantine:
            self.stdout.write(
                "TEMPORAL_INVALID match IDs: "
                + ", ".join(str(r["match_id"]) for r in temporal_quarantine)
            )

        self.stdout.write(
            ""
        )

        self.stdout.write(
            "ALL SETTLED — DESCRIPTIVE ONLY"
        )

        self.stdout.write(
            f"N={metrics['n']} "
            f"ACC={fmt(metrics['accuracy'])}"
        )

        self.stdout.write(
            "PRIMARY decisiveness-deficit AUC: "
            + fmt(
                metrics[
                    "primary_auc"
                ]
            )
        )

        self.stdout.write(
            "market-support conditional AUC: "
            + fmt(
                metrics[
                    "market_support_conditional_auc"
                ]
            )
        )

        self.stdout.write(
            "disagreement conditional AUC: "
            + fmt(
                metrics[
                    "disagreement_conditional_auc"
                ]
            )
        )

        self.stdout.write(
            "double conditional AUC: "
            + fmt(
                metrics[
                    "double_conditional_auc"
                ]
            )
        )

        self.stdout.write(
            ""
        )

        self.stdout.write(
            "FROZEN GATES"
        )

        for key, value in GATES.items():
            self.stdout.write(
                f"{key}: {value:.2f}"
            )

        self.stdout.write(
            ""
        )

        self.stdout.write(
            "CHECKPOINTS"
        )

        for checkpoint in CHECKPOINTS:

            status, joined = checkpoint_prefix(
                candidates,
                settlements,
                checkpoint,
            )

            self.stdout.write(
                f"N={checkpoint}: "
                f"{len(joined)}/{checkpoint} "
                f"{status}"
            )

            if status == "READY":

                result = evaluate_rows(
                    joined
                )

                self.stdout.write(
                    "  PRIMARY="
                    + fmt(
                        result[
                            "primary_auc"
                        ]
                    )
                )

                self.stdout.write(
                    "  MARKET_COND="
                    + fmt(
                        result[
                            "market_support_conditional_auc"
                        ]
                    )
                )

                self.stdout.write(
                    "  DISAGREEMENT_COND="
                    + fmt(
                        result[
                            "disagreement_conditional_auc"
                        ]
                    )
                )

                self.stdout.write(
                    "  DOUBLE="
                    + fmt(
                        result[
                            "double_conditional_auc"
                        ]
                    )
                )

        self.stdout.write(
            ""
        )

        self.stdout.write(
            "DECISION: evidence collection only; "
            "no automatic routing or product change."
        )
