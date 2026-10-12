"""Frozen M7 Candidate Outcome scorer utilities."""

from pathlib import Path

import hashlib
import json

import joblib
import numpy as np

from django.core.management.base import CommandError


UNIVERSAL_FEATURES = (
    "odds",
    "market_probability",
    "market_rank",
    "is_market_favorite",

    "outcome_H",
    "outcome_D",
    "outcome_A",

    "m2b_probability",
    "m3b_probability",
    "m4_probability",

    "fp3_avg_probability",

    "fp3_probability_std",
    "fp3_probability_range",

    "fp3_market_edge",

    "m2b_market_edge",
    "m3b_market_edge",
    "m4_market_edge",

    "m2b_m3b_abs_gap",
    "m2b_m4_abs_gap",
    "m3b_m4_abs_gap",
)


RICH_EXTRA_FEATURES = (
    "m5_probability",
    "m6_probability",

    "rich_avg_probability",
    "all5_avg_probability",

    "rich_market_edge",
    "all5_market_edge",

    "m5_market_edge",
    "m6_market_edge",

    "m5_m6_abs_gap",

    "rich_fp3_gap",

    "five_model_probability_std",
    "five_model_probability_range",
)


RICH_FEATURES = (
    UNIVERSAL_FEATURES
    + RICH_EXTRA_FEATURES
)


def sha256(path):
    return hashlib.sha256(
        Path(path).read_bytes()
    ).hexdigest()


def universal_vector(row):
    outcome = int(
        row["outcome"]
    )

    market = float(
        row["market_probability"]
    )

    p2 = float(
        row["m2b_probability"]
    )

    p3 = float(
        row["m3b_probability"]
    )

    p4 = float(
        row["m4_probability"]
    )

    fp3 = float(
        row["fp3_avg_probability"]
    )

    values = np.asarray(
        [
            p2,
            p3,
            p4,
        ],
        dtype=float,
    )

    return np.asarray(
        [
            float(row["odds"]),
            market,
            float(row["market_rank"]),
            float(
                bool(
                    row["is_market_favorite"]
                )
            ),

            float(outcome == 0),
            float(outcome == 1),
            float(outcome == 2),

            p2,
            p3,
            p4,

            fp3,

            float(
                np.std(values)
            ),

            float(
                np.max(values)
                - np.min(values)
            ),

            fp3 - market,

            p2 - market,
            p3 - market,
            p4 - market,

            abs(p2 - p3),
            abs(p2 - p4),
            abs(p3 - p4),
        ],
        dtype=float,
    )


def rich_vector(row):
    if (
        row.get("m5_probability")
        is None
        or row.get("m6_probability")
        is None
        or row.get("rich_avg_probability")
        is None
        or row.get("all5_avg_probability")
        is None
    ):
        raise ValueError(
            "M7R requires FP4A rich candidate"
        )

    base = universal_vector(
        row
    )

    market = float(
        row["market_probability"]
    )

    p2 = float(
        row["m2b_probability"]
    )

    p3 = float(
        row["m3b_probability"]
    )

    p4 = float(
        row["m4_probability"]
    )

    p5 = float(
        row["m5_probability"]
    )

    p6 = float(
        row["m6_probability"]
    )

    fp3 = float(
        row["fp3_avg_probability"]
    )

    rich = float(
        row["rich_avg_probability"]
    )

    all5 = float(
        row["all5_avg_probability"]
    )

    five = np.asarray(
        [
            p2,
            p3,
            p4,
            p5,
            p6,
        ],
        dtype=float,
    )

    extra = np.asarray(
        [
            p5,
            p6,

            rich,
            all5,

            rich - market,
            all5 - market,

            p5 - market,
            p6 - market,

            abs(p5 - p6),

            rich - fp3,

            float(
                np.std(five)
            ),

            float(
                np.max(five)
                - np.min(five)
            ),
        ],
        dtype=float,
    )

    return np.concatenate(
        [
            base,
            extra,
        ]
    )


def load_frozen_m7r(root):
    root = Path(root)

    manifest_path = (
        root
        / "manifest.json"
    )

    model_path = (
        root
        / "m7r_model.joblib"
    )

    if not manifest_path.exists():
        raise CommandError(
            "M7 manifest missing"
        )

    if not model_path.exists():
        raise CommandError(
            "M7R model missing"
        )

    manifest = json.loads(
        manifest_path.read_text()
    )

    if (
        manifest.get("rich_features")
        != list(RICH_FEATURES)
    ):
        raise CommandError(
            "M7R feature schema mismatch"
        )

    if (
        sha256(model_path)
        != manifest.get("m7r_sha256")
    ):
        raise CommandError(
            "M7R artifact hash mismatch"
        )

    model = joblib.load(
        model_path
    )

    return (
        model,
        manifest,
    )


def predict_m7r(
    model,
    rows,
):
    if not rows:
        return np.empty(
            0,
            dtype=float,
        )

    x = np.asarray(
        [
            rich_vector(row)
            for row in rows
        ],
        dtype=float,
    )

    probabilities = np.asarray(
        model.predict_proba(x),
        dtype=float,
    )

    classes = list(
        model.named_steps[
            "logistic"
        ].classes_
    )

    if classes != [0, 1]:
        raise CommandError(
            f"Unexpected M7R classes: {classes}"
        )

    return probabilities[:, 1]
