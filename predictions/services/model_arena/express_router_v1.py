from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path


EXPERIMENT = "express_router_v1"

PAIRWISE_FREEZE = Path(
    "artifacts/model_arena/"
    "unified_market_pairwise_v2/"
    "prospective_freeze.json"
)

ARTIFACT_DIR = Path(
    "artifacts/model_arena/"
    "express_router_v1"
)

FREEZE_PATH = (
    ARTIFACT_DIR
    / "prospective_freeze.json"
)

EXPECTED_PAIRWISE_FREEZE_SHA256 = (
    "7ca9297340a55e14bec880f3e55dd34f331012c4ce09614bc1f59f59d70977e5"
)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()

    with open(path, "rb") as f:
        for chunk in iter(
            lambda: f.read(1024 * 1024),
            b"",
        ):
            h.update(chunk)

    return h.hexdigest()


def leg_eligible(
    *,
    selected_market: str,
    selected_outcome: str,
    odds: float,
) -> bool:
    odds = float(odds)

    return (
        selected_market == "1X2"
        and selected_outcome in {"H", "A"}
        and 1.15 <= odds < 1.40
    )


def freeze():
    if FREEZE_PATH.exists():
        raise RuntimeError(
            f"freeze already exists: {FREEZE_PATH}"
        )

    if not PAIRWISE_FREEZE.exists():
        raise RuntimeError(
            "Pairwise v2 freeze missing"
        )

    actual_parent_sha = (
        sha256_file(PAIRWISE_FREEZE)
    )

    if (
        actual_parent_sha
        != EXPECTED_PAIRWISE_FREEZE_SHA256
    ):
        raise RuntimeError(
            "Pairwise v2 freeze SHA mismatch"
        )

    ARTIFACT_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    payload = {
        "schema_version": 1,

        "experiment":
            EXPERIMENT,

        "frozen_at":
            datetime.now(
                timezone.utc
            ).isoformat(),

        "status":
            "PROSPECTIVE_ONLY",

        "product_use":
            False,

        "automatic_promotion":
            False,

        "threshold_tuning":
            False,

        "parent_selector":
            "unified_market_pairwise_v2",

        "parent_selector_freeze_sha256":
            EXPECTED_PAIRWISE_FREEZE_SHA256,

        "timezone":
            "Europe/Kyiv",

        "leg_rule": {
            "selected_market":
                "1X2",

            "selected_outcomes": [
                "H",
                "A",
            ],

            "odds_min_inclusive":
                1.15,

            "odds_max_exclusive":
                1.40,
        },

        "builders": {
            "PRIMARY_2LEG": {
                "legs":
                    2,

                "max_expresses_per_kyiv_day":
                    1,

                "selection_order":
                    "kickoff_then_match_id",

                "combined_odds_min_inclusive":
                    1.40,

                "leg_reuse_within_express":
                    False,
            },

            "SECONDARY_3LEG": {
                "legs":
                    3,

                "max_expresses_per_kyiv_day":
                    1,

                "selection_order":
                    "kickoff_then_match_id",

                "combined_odds_min_inclusive":
                    1.40,

                "leg_reuse_within_express":
                    False,
            },
        },

        "historical_development": {
            "universe":
                (
                    "Pairwise v2 whole-Kyiv-day "
                    "walk-forward"
                ),

            "independent_days":
                6,

            "eligible_legs": {
                "n":
                    63,

                "accuracy":
                    0.8095238095238095,

                "break_even":
                    0.789,

                "edge":
                    0.021,

                "avg_odds":
                    1.272,

                "roi":
                    0.0240,
            },

            "primary_2leg": {
                "n":
                    6,

                "hit_rate":
                    0.8333333333333334,

                "avg_odds":
                    1.632,

                "roi":
                    0.3610,

                "positive_days":
                    5,

                "negative_days":
                    1,
            },

            "secondary_3leg": {
                "n":
                    5,

                "hit_rate":
                    0.80,

                "avg_odds":
                    2.084,

                "roi":
                    0.6820,

                "positive_days":
                    4,

                "negative_days":
                    1,
            },
        },

        "checkpoints": {
            "PRIMARY_2LEG": [
                25,
                50,
                100,
            ],

            "SECONDARY_3LEG": [
                25,
                50,
                100,
            ],

            "LEGS": [
                100,
                250,
                500,
            ],
        },

        "scientific_guard": [
            (
                "Historical development is complete; "
                "no further threshold tuning."
            ),
            (
                "Historical express ROI is exploratory "
                "because only six independent Kyiv days "
                "were observed."
            ),
            (
                "Micro price bands must not be used "
                "to alter the frozen leg rule."
            ),
            (
                "OU25 and BTTS are excluded from "
                "Express Router v1."
            ),
            (
                "One primary and one secondary express "
                "maximum per Kyiv calendar day."
            ),
            (
                "Promotion requires independent "
                "prospective evidence."
            ),
        ],
    }

    FREEZE_PATH.write_text(
        json.dumps(
            payload,
            indent=2,
            ensure_ascii=False,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )

    return payload
