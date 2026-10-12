"""Prospective Candidate Outcome v2: five-model probability layer."""

import hashlib
import json
from pathlib import Path

import joblib
import numpy as np

from django.core.management.base import CommandError

from .candidate_outcomes import (
    candidate_band,
    entropy,
    market_rank,
    model_features,
    outcome_margin,
    rebuild_states,
)

from .models.direct_hgb_context import (
    predict_probabilities as predict_m3b,
)

from .models.direct_hgb_rich_stats import (
    predict_probabilities as predict_m5,
)

from .models.poisson_context import (
    lambdas_to_probabilities,
    predict_lambdas,
)

from .models.poisson_rich_stats import (
    predict_lambdas as predict_m6_lambdas,
)

from .models.two_stage import (
    predict_probabilities as predict_m4,
)

from .prospective_v2 import (
    load_models,
)


OUTCOME_KEYS = {
    0: "H",
    1: "D",
    2: "A",
}


def sha256(path):
    return hashlib.sha256(
        Path(path).read_bytes()
    ).hexdigest()


def load_freeze(root):
    path = root / "freeze.json"
    sha_path = root / "freeze.sha256"

    expected = (
        sha_path.read_text()
        .strip()
        .split()[0]
    )

    actual = sha256(path)

    if expected != actual:
        raise CommandError(
            "Candidate v2 freeze hash mismatch"
        )

    payload = json.loads(
        path.read_text()
    )

    for name, info in payload[
        "models"
    ].items():

        model_path = Path(
            info["path"]
        )

        if (
            not model_path.exists()
            or sha256(model_path)
            != info["sha256"]
        ):
            raise CommandError(
                f"Frozen {name} artifact changed"
            )

    return payload, actual


def load_five_models(
    freeze,
    frozen_v1_root,
):
    m2, m3, m4 = load_models(
        frozen_v1_root
    )

    m5 = joblib.load(
        Path(
            freeze[
                "models"
            ]["M5"]["path"]
        )
    )

    m6 = joblib.load(
        Path(
            freeze[
                "models"
            ]["M6"]["path"]
        )
    )

    return (
        m2,
        m3,
        m4,
        m5,
        m6,
    )


def predict_five(
    *,
    target,
    fp3_state,
    rich_state,
    m2,
    m3,
    m4,
    m5,
    m6,
):
    fp3_x = np.asarray(
        [
            fp3_state.build(
                target
            )
        ],
        dtype=float,
    )

    lh, la = predict_lambdas(
        m2,
        fp3_x,
    )

    p2 = np.asarray(
        lambdas_to_probabilities(
            lh,
            la,
        )[0],
        dtype=float,
    )

    p3 = np.asarray(
        predict_m3b(
            m3,
            fp3_x,
        )[0],
        dtype=float,
    )

    p4 = np.asarray(
        predict_m4(
            m4,
            fp3_x,
        )[0],
        dtype=float,
    )

    p5 = None
    p6 = None

    if rich_state.is_eligible(
        target
    ):
        rich_x = np.asarray(
            [
                rich_state.build(
                    target
                )
            ],
            dtype=float,
        )

        p5 = np.asarray(
            predict_m5(
                m5,
                rich_x,
            )[0],
            dtype=float,
        )

        lh6, la6 = (
            predict_m6_lambdas(
                m6,
                rich_x,
            )
        )

        p6 = np.asarray(
            lambdas_to_probabilities(
                lh6,
                la6,
            )[0],
            dtype=float,
        )

    fp3_avg = (
        p2 + p3 + p4
    ) / 3.0

    rich_avg = None
    all5_avg = None

    if (
        p5 is not None
        and p6 is not None
    ):
        rich_avg = (
            p5 + p6
        ) / 2.0

        all5_avg = (
            p2
            + p3
            + p4
            + p5
            + p6
        ) / 5.0

    return {
        "M2b": p2,
        "M3b": p3,
        "M4": p4,
        "M5": p5,
        "M6": p6,
        "FP3_AVG": fp3_avg,
        "RICH_AVG": rich_avg,
        "ALL5_AVG": all5_avg,
    }
