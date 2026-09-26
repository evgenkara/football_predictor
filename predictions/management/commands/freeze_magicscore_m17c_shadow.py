import subprocess

from django.core.management.base import BaseCommand

from predictions.services.model_arena.btts_m13_shadow import (
    load_freeze as load_m13_freeze,
)

from predictions.services.model_arena.m17c_btts_decisiveness_shadow import (
    CHECKPOINTS,
    EXPERIMENT,
    FREEZE,
    GATES,
    HYPOTHESIS_ORIGIN,
    ROOT,
    sha256_payload,
    utcnow,
    write_json_atomic,
)


class Command(BaseCommand):
    help = "Create one-time M17C BTTS decisiveness prospective freeze."

    def handle(
        self,
        *args,
        **options,
    ):
        path = ROOT / FREEZE

        if path.exists():
            raise RuntimeError(
                f"M17C freeze already exists: {path}"
            )

        source_commit = subprocess.check_output(
            [
                "git",
                "rev-parse",
                "HEAD",
            ],
            text=True,
        ).strip()

        m13_freeze, m13_digest = (
            load_m13_freeze()
        )

        frozen_at = utcnow()

        payload = {
            "experiment": EXPERIMENT,

            "frozen_at": (
                frozen_at.isoformat()
            ),

            "source_commit": (
                source_commit
            ),

            "m13_freeze_sha256": (
                m13_digest
            ),

            "m13_frozen_at": (
                m13_freeze[
                    "frozen_at"
                ]
            ),

            "primary": (
                "1 - abs(P_M13U_YES - P_M13U_NO)"
            ),

            "direction": (
                "higher_is_higher_selected_side_error_risk"
            ),

            "selected_side": (
                "argmax(P_M13U_YES,P_M13U_NO)"
            ),

            "checkpoints": list(
                CHECKPOINTS
            ),

            "gates": dict(
                GATES
            ),

            "orthogonality_controls": [
                "selected_market_probability_quintiles",
                "abs_model_market_disagreement_quintiles",
                "market_support_x_disagreement_5x5",
            ],

            "hypothesis_origin": dict(
                HYPOTHESIS_ORIGIN
            ),

            "historical_m17b_confirmatory_excluded": True,

            "product_use": False,

            "auto_promotion": False,
        }

        write_json_atomic(
            path,
            payload,
        )

        digest = sha256_payload(
            payload
        )

        self.stdout.write(
            "MAGICSCORE M17C PROSPECTIVE FREEZE"
        )

        self.stdout.write(
            f"Frozen at: {payload['frozen_at']}"
        )

        self.stdout.write(
            f"Source commit: {source_commit}"
        )

        self.stdout.write(
            f"M13U SHA256: {m13_digest}"
        )

        self.stdout.write(
            f"Checkpoints: {payload['checkpoints']}"
        )

        self.stdout.write(
            f"Gates: {payload['gates']}"
        )

        self.stdout.write(
            f"SHA256: {digest}"
        )
