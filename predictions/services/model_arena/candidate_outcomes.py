"""Prospective Candidate Outcome Dataset v1."""

import hashlib
import json
import math
from pathlib import Path

import joblib
import numpy as np

from django.core.management.base import (
    CommandError,
)

from .models.context_features import (
    ContextFeatureState,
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

from .models.rich_stats_context import (
    RichStatsFeatureState,
    load_complete_fp4a_stats,
)

from .models.two_stage import (
    predict_probabilities as predict_m4,
)

from .post_holdout import (
    build_post_holdout_targets,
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
    digest = hashlib.sha256()

    with Path(path).open(
        "rb"
    ) as stream:
        for chunk in iter(
            lambda: stream.read(
                1024 * 1024
            ),
            b"",
        ):
            digest.update(
                chunk
            )

    return digest.hexdigest()


def load_candidate_freeze(
    root,
):
    path = (
        root
        / "freeze.json"
    )

    sha_path = (
        root
        / "freeze.sha256"
    )

    if not path.exists():
        raise CommandError(
            f"Missing freeze: {path}"
        )

    if not sha_path.exists():
        raise CommandError(
            f"Missing freeze hash: {sha_path}"
        )

    expected = (
        sha_path
        .read_text()
        .strip()
        .split()[0]
    )

    actual = sha256(
        path
    )

    if actual != expected:
        raise CommandError(
            "Candidate freeze SHA mismatch"
        )

    payload = json.loads(
        path.read_text()
    )

    # Models themselves are also frozen.
    for name, info in (
        payload["models"]
        .items()
    ):
        model_path = Path(
            info["path"]
        )

        if not model_path.exists():
            raise CommandError(
                f"Frozen {name} missing: "
                f"{model_path}"
            )

        current = sha256(
            model_path
        )

        if current != info[
            "sha256"
        ]:
            raise CommandError(
                f"Frozen {name} hash changed"
            )

    return (
        payload,
        actual,
    )


def load_all_models(
    *,
    frozen_v1_root,
    candidate_freeze,
):
    m2, m3, m4 = load_models(
        frozen_v1_root
    )

    m5_path = Path(
        candidate_freeze[
            "models"
        ]["M5"]["path"]
    )

    m5 = joblib.load(
        m5_path
    )

    return (
        m2,
        m3,
        m4,
        m5,
    )


def rebuild_states(
    as_of,
):
    """
    Build both universal FP3 state and optional FP4A specialist state
    strictly from finished matches known before collection time.
    """

    targets = (
        build_post_holdout_targets(
            as_of
        )
    )

    stats_by_match = (
        load_complete_fp4a_stats(
            end=as_of
        )
    )

    fp3 = ContextFeatureState()

    rich = RichStatsFeatureState(
        stats_by_match
    )

    for target in targets:
        fp3.update(
            target
        )

        rich.update(
            target
        )

    return {
        "fp3": fp3,
        "rich": rich,
        "history_n": len(
            targets
        ),
        "rich_source_n": len(
            stats_by_match
        ),
    }


def predict_all(
    *,
    target,
    fp3_state,
    rich_state,
    m2,
    m3,
    m4,
    m5,
):
    fp3_features = np.asarray(
        [
            fp3_state.build(
                target
            )
        ],
        dtype=float,
    )

    lh, la = predict_lambdas(
        m2,
        fp3_features,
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
            fp3_features,
        )[0],
        dtype=float,
    )

    p4 = np.asarray(
        predict_m4(
            m4,
            fp3_features,
        )[0],
        dtype=float,
    )

    p5 = None

    if rich_state.is_eligible(
        target
    ):
        rich_features = np.asarray(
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
                rich_features,
            )[0],
            dtype=float,
        )

    return {
        "M2b": p2,
        "M3b": p3,
        "M4": p4,
        "M5": p5,
    }


def entropy(
    probabilities,
):
    p = np.asarray(
        probabilities,
        dtype=float,
    )

    p = np.clip(
        p,
        1e-15,
        1.0,
    )

    return float(
        -np.sum(
            p * np.log(p)
        )
    )


def outcome_margin(
    probabilities,
    outcome,
):
    p = np.asarray(
        probabilities,
        dtype=float,
    )

    others = np.delete(
        p,
        outcome,
    )

    return float(
        p[outcome]
        - np.max(others)
    )


def candidate_band(
    odds,
):
    if (
        odds >= 1.40
        and odds < 2.50
    ):
        return (
            "PRIMARY_140_250"
        )

    if (
        odds >= 2.50
        and odds <= 3.00
    ):
        return (
            "SHADOW_250_300"
        )

    return None


def market_rank(
    market_p,
    outcome,
):
    order = list(
        np.argsort(
            -np.asarray(
                market_p
            )
        )
    )

    return (
        order.index(
            outcome
        )
        + 1
    )


def model_features(
    *,
    probabilities,
    outcome,
):
    available = {
        name: p
        for name, p
        in probabilities.items()
        if p is not None
    }

    values = np.asarray(
        [
            p[outcome]
            for p
            in available.values()
        ],
        dtype=float,
    )

    argmaxes = {
        name: int(
            np.argmax(
                p
            )
        )
        for name, p
        in available.items()
    }

    return {
        "model_probability_mean": float(
            np.mean(values)
        ),

        "model_probability_min": float(
            np.min(values)
        ),

        "model_probability_max": float(
            np.max(values)
        ),

        "model_probability_std": float(
            np.std(values)
        ),

        "model_probability_range": float(
            np.max(values)
            - np.min(values)
        ),

        "model_vote_count": int(
            sum(
                value == outcome
                for value
                in argmaxes.values()
            )
        ),

        "available_model_count": int(
            len(
                available
            )
        ),

        "argmaxes": argmaxes,
    }
