from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path


EXPERIMENT = "value_router_v1"

PAIRWISE_FREEZE = Path(
    "artifacts/model_arena/"
    "unified_market_pairwise_v2/"
    "prospective_freeze.json"
)

ARTIFACT_DIR = Path(
    "artifacts/model_arena/"
    "value_router_v1"
)

FREEZE_PATH = (
    ARTIFACT_DIR /
    "prospective_freeze.json"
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


def route(
    *,
    selected_market: str,
    selected_outcome: str,
    odds: float,
) -> str:
    odds = float(odds)

    if (
        selected_market == "1X2"
        and selected_outcome == "H"
        and 1.40 <= odds < 1.60
    ):
        return "PRIMARY_SINGLE"

    if (
        selected_market == "BTTS"
        and selected_outcome == "YES"
        and 1.40 <= odds < 1.60
    ):
        return "PRIMARY_SINGLE"

    return "NO_PICK"


def freeze():
    if FREEZE_PATH.exists():
        raise RuntimeError(
            f"freeze already exists: {FREEZE_PATH}"
        )

    if not PAIRWISE_FREEZE.exists():
        raise RuntimeError(
            "Pairwise v2 freeze missing"
        )

    actual_pairwise_sha = (
        sha256_file(PAIRWISE_FREEZE)
    )

    if actual_pairwise_sha != (
        EXPECTED_PAIRWISE_FREEZE_SHA256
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
        "experiment": EXPERIMENT,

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

        "rules": [
            {
                "name":
                    "PRIMARY_SINGLE_1X2_HOME",
                "selected_market":
                    "1X2",
                "selected_outcome":
                    "H",
                "odds_min_inclusive":
                    1.40,
                "odds_max_exclusive":
                    1.60,
                "decision":
                    "PRIMARY_SINGLE",
            },
            {
                "name":
                    "PRIMARY_SINGLE_BTTS_YES",
                "selected_market":
                    "BTTS",
                "selected_outcome":
                    "YES",
                "odds_min_inclusive":
                    1.40,
                "odds_max_exclusive":
                    1.60,
                "decision":
                    "PRIMARY_SINGLE",
            },
        ],

        "default_decision":
            "NO_PICK",

        "historical_discovery": {
            "universe":
                "PAIRWISE v2 PRIMARY_ALIGNED6H OOF",

            "oof_decisions":
                472,

            "selected":
                77,

            "coverage":
                77 / 472,

            "accuracy":
                0.7272727272727273,

            "avg_odds":
                1.506,

            "profit_units":
                7.31,

            "roi":
                0.0950,

            "positive_folds":
                5,

            "negative_folds":
                1,

            "1x2_home": {
                "n": 36,
                "accuracy": 0.75,
                "roi": 0.11,
            },

            "btts_yes": {
                "n": 41,
                "accuracy":
                    0.7073170731707317,
                "roi": 0.0818,
            },
        },

        "scientific_guard": [
            "Historical development is complete.",
            "Historical thresholds may not be changed after freeze.",
            "No historical holdout claim remains.",
            "Promotion requires independent prospective evidence.",
            "OU25 is excluded from Value Router v1.",
            "Odds >=1.60 are excluded from Value Router v1.",
            "Odds <1.40 are reserved for separate express research.",
        ],

        "checkpoints": [
            50,
            100,
            250,
        ],
    }

    FREEZE_PATH.write_text(
        json.dumps(
            payload,
            indent=2,
            ensure_ascii=False,
            sort_keys=True,
        ) + "\n",
        encoding="utf-8",
    )

    return payload
