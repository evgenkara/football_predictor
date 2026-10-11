"""Prospective Selection V2 helpers.

Frozen research models:
- M2b Poisson FP3
- M3b Direct HGB FP3
- M4 Two-Stage FP3 (monitoring only)

Selection rules are read from the immutable freeze manifest.
"""

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path

import joblib
import numpy as np
from django.core.management.base import CommandError
from django.utils.dateparse import parse_datetime

from predictions.management.commands.report_magicscore_v091 import (
    _predicted_outcome_median_odds,
)

from .models.context_features import ContextFeatureState
from .post_holdout import build_post_holdout_targets
from .models.poisson_context import (
    lambdas_to_probabilities,
    predict_lambdas,
)
from .models.direct_hgb_context import (
    predict_probabilities as predict_m3b,
)
from .models.two_stage import (
    predict_probabilities as predict_m4,
)


OUTCOME_KEYS = {
    0: "H",
    1: "D",
    2: "A",
}


@dataclass(frozen=True)
class ProspectiveTarget:
    match_id: int
    kickoff: object
    home_team_id: int
    away_team_id: int
    tournament_id: int
    season_id: int


def sha256(path):
    digest = hashlib.sha256()

    with Path(path).open("rb") as stream:
        for chunk in iter(
            lambda: stream.read(1024 * 1024),
            b"",
        ):
            digest.update(chunk)

    return digest.hexdigest()


def load_freeze(root):
    path = root / "selection_v2_candidate_freeze.json"
    sha_path = root / "selection_v2_candidate_freeze.sha256"

    if not path.exists():
        raise CommandError(
            f"Missing Selection V2 freeze: {path}"
        )

    if not sha_path.exists():
        raise CommandError(
            f"Missing Selection V2 hash: {sha_path}"
        )

    expected = (
        sha_path.read_text()
        .strip()
        .split()[0]
    )

    actual = sha256(path)

    if actual != expected:
        raise CommandError(
            "Selection V2 freeze SHA256 mismatch"
        )

    payload = json.loads(
        path.read_text()
    )

    frozen_at = parse_datetime(
        payload["frozen_at"]
    )

    if frozen_at is None:
        raise CommandError(
            "Invalid frozen_at in Selection V2 manifest"
        )

    return (
        payload,
        frozen_at,
        actual,
    )


def load_verified_model(
    model_path,
    manifest_path,
):
    if not model_path.exists():
        raise CommandError(
            f"Missing frozen model: {model_path}"
        )

    if not manifest_path.exists():
        raise CommandError(
            f"Missing model manifest: {manifest_path}"
        )

    manifest = json.loads(
        manifest_path.read_text()
    )

    expected = manifest.get(
        "model_sha256"
    )

    actual = sha256(
        model_path
    )

    if actual != expected:
        raise CommandError(
            f"Frozen model hash mismatch: {model_path}"
        )

    return joblib.load(
        model_path
    )


def load_models(root):
    m2 = load_verified_model(
        root
        / "models"
        / "m2b_poisson_context"
        / "models.joblib",
        root
        / "models"
        / "m2b_poisson_context"
        / "manifest.json",
    )

    m3 = load_verified_model(
        root
        / "models"
        / "m3b_direct_hgb_context"
        / "model.joblib",
        root
        / "models"
        / "m3b_direct_hgb_context"
        / "manifest.json",
    )

    m4 = load_verified_model(
        root
        / "models"
        / "m4_two_stage"
        / "models.joblib",
        root
        / "models"
        / "m4_two_stage"
        / "manifest.json",
    )

    return m2, m3, m4


def rebuild_state(as_of):
    """
    Reconstruct FP3 state using only matches that are already
    finished at collection time.

    This is deliberately slower but safer for the first prospective
    experiment. Optimisation/caching can come later.
    """
    state = ContextFeatureState()

    targets = build_post_holdout_targets(
        as_of
    )

    for target in targets:
        state.update(
            target
        )

    return state, len(targets)


def target_from_match(match):
    return ProspectiveTarget(
        match_id=match.id,
        kickoff=match.start_timestamp,
        home_team_id=match.home_team_id,
        away_team_id=match.away_team_id,
        tournament_id=match.tournament_id,
        season_id=match.season_id,
    )


def predict_models(
    *,
    state,
    target,
    m2,
    m3,
    m4,
):
    features = np.asarray(
        [
            state.build(
                target
            )
        ],
        dtype=float,
    )

    lh, la = predict_lambdas(
        m2,
        features,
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
            features,
        )[0],
        dtype=float,
    )

    p4 = np.asarray(
        predict_m4(
            m4,
            features,
        )[0],
        dtype=float,
    )

    return p2, p3, p4


def market_from_snapshot(snapshot):
    odds = []

    for outcome in (
        "H",
        "D",
        "A",
    ):
        value = _predicted_outcome_median_odds(
            snapshot,
            outcome,
        )

        if value is None:
            return None

        try:
            value = float(value)
        except (
            TypeError,
            ValueError,
        ):
            return None

        if (
            not np.isfinite(value)
            or value <= 1.0
        ):
            return None

        odds.append(
            value
        )

    odds = np.asarray(
        odds,
        dtype=float,
    )

    implied = (
        1.0 / odds
    )

    overround = float(
        np.sum(
            implied
        )
    )

    market_p = (
        implied
        / overround
    )

    return {
        "odds": odds,
        "market_p": market_p,
        "overround": overround,
        "favorite": int(
            np.argmax(
                market_p
            )
        ),
    }


def evaluate_rules(
    *,
    freeze,
    p2,
    p3,
    market,
):
    pred2 = int(
        np.argmax(
            p2
        )
    )

    pred3 = int(
        np.argmax(
            p3
        )
    )

    if pred2 != pred3:
        return []

    pick = pred2

    if pick != market["favorite"]:
        return []

    odds = float(
        market["odds"][
            pick
        ]
    )

    requirements = freeze[
        "market_requirements"
    ]

    if odds < float(
        requirements[
            "odds_min_inclusive"
        ]
    ):
        return []

    if odds >= float(
        requirements[
            "odds_max_exclusive"
        ]
    ):
        return []

    min_confidence = float(
        min(
            np.max(p2),
            np.max(p3),
        )
    )

    model_probability = float(
        (
            p2[pick]
            + p3[pick]
        )
        / 2.0
    )

    market_probability = float(
        market[
            "market_p"
        ][pick]
    )

    edge = (
        model_probability
        - market_probability
    )

    qualified = []

    for rule_name, rule in freeze[
        "candidates"
    ].items():

        if min_confidence < float(
            rule[
                "min_confidence"
            ]
        ):
            continue

        if edge > float(
            rule[
                "max_edge"
            ]
        ):
            continue

        qualified.append(
            {
                "rule": rule_name,
                "role": rule[
                    "role"
                ],
                "pick": pick,
                "pick_key": OUTCOME_KEYS[
                    pick
                ],
                "odds": odds,
                "min_confidence": (
                    min_confidence
                ),
                "model_probability": (
                    model_probability
                ),
                "market_probability": (
                    market_probability
                ),
                "edge": edge,
            }
        )

    return qualified
