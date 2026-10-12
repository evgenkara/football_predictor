from __future__ import annotations

import gzip
import hashlib
import json
import math
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    log_loss,
    roc_auc_score,
)
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler


EXPERIMENT = "predictability_engine_v2_baseline_v1"

FREEZE_DIR = Path(
    "artifacts/model_lab/"
    "predictability_engine_v2/"
    "candidate_matrix_v2_training_freeze_v1"
)

FEATURE_PATH = (
    FREEZE_DIR
    / "features.jsonl.gz"
)

TARGET_PATH = (
    FREEZE_DIR
    / "targets.jsonl.gz"
)

FREEZE_PATH = (
    FREEZE_DIR
    / "freeze.json"
)

ROOT = Path(
    "artifacts/model_lab/"
    "predictability_engine_v2/"
    "baseline_v1"
)

OOF_PATH = (
    ROOT
    / "oof_predictions.jsonl.gz"
)

REPORT_JSON = (
    ROOT
    / "report.json"
)

REPORT_TXT = (
    ROOT
    / "report.txt"
)


MARKETS = (
    "1X2",
    "OU25",
    "BTTS",
)


# ============================================================
# IO / FREEZE
# ============================================================


def sha256(path):
    h = hashlib.sha256()

    with open(path, "rb") as f:
        while True:
            chunk = f.read(
                1024 * 1024
            )

            if not chunk:
                break

            h.update(chunk)

    return h.hexdigest()


def verify_freeze():
    freeze = json.loads(
        FREEZE_PATH.read_text(
            encoding="utf-8"
        )
    )

    if freeze.get(
        "status"
    ) != "FROZEN_TRAINING_INPUT":
        raise RuntimeError(
            "Invalid Candidate Matrix v2 freeze"
        )

    for name, info in (
        freeze["files"].items()
    ):
        path = (
            FREEZE_DIR
            / name
        )

        if not path.exists():
            raise RuntimeError(
                f"Frozen artifact missing: {path}"
            )

        actual = sha256(
            path
        )

        expected = info[
            "sha256"
        ]

        if actual != expected:
            raise RuntimeError(
                "Frozen artifact changed: "
                f"{name} "
                f"expected={expected} "
                f"actual={actual}"
            )

    return freeze


def read_jsonl_gz(path):
    with gzip.open(
        path,
        "rt",
        encoding="utf-8",
    ) as f:
        return [
            json.loads(line)
            for line in f
            if line.strip()
        ]


def write_jsonl_gz(
    path,
    rows,
):
    tmp = Path(
        str(path) + ".tmp"
    )

    with gzip.open(
        tmp,
        "wt",
        encoding="utf-8",
    ) as f:
        for row in rows:
            f.write(
                json.dumps(
                    row,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(
                        ",",
                        ":",
                    ),
                )
                + "\n"
            )

    tmp.replace(
        path
    )


# ============================================================
# FEATURES
# ============================================================


def argmax_side(probability):
    return max(
        probability,
        key=lambda key:
            probability[key],
    )


def top_margin(probability):
    values = sorted(
        (
            float(x)
            for x
            in probability.values()
        ),
        reverse=True,
    )

    return (
        values[0]
        - values[1]
    )


def normalized_entropy(
    probability,
):
    values = [
        float(x)
        for x
        in probability.values()
        if float(x) > 0.0
    ]

    if len(values) <= 1:
        return 0.0

    entropy = -sum(
        p * math.log(p)
        for p in values
    )

    return (
        entropy
        / math.log(
            len(values)
        )
    )


def selected_value(
    mapping,
    side,
):
    if not mapping:
        return None

    value = mapping.get(
        side
    )

    if value is None:
        return None

    return float(
        value
    )


def provider_features(
    provider,
    side,
):
    available = bool(
        provider.get(
            "available",
            False,
        )
    )

    causal = bool(
        provider.get(
            "causal_available",
            False,
        )
    )

    stale = bool(
        provider.get(
            "stale",
            False,
        )
    )

    result = {
        "available":
            float(available),

        "causal_available":
            float(causal),

        "stale":
            float(stale),

        "age_min":
            (
                float(
                    provider[
                        "age_min"
                    ]
                )
                if causal
                and provider.get(
                    "age_min"
                ) is not None
                else None
            ),

        "selected_support":
            (
                selected_value(
                    provider.get(
                        "probability"
                    ),
                    side,
                )
                if available
                else None
            ),

        "bookmaker_count":
            (
                float(
                    provider[
                        "bookmaker_count"
                    ]
                )
                if available
                else None
            ),

        "median_overround":
            (
                float(
                    provider[
                        "median_overround"
                    ]
                )
                if available
                else None
            ),

        "dispersion_pp":
            (
                float(
                    provider[
                        "within_provider_dispersion_pp"
                    ]
                )
                if available
                else None
            ),

        "movement_available":
            float(
                available
                and provider.get(
                    "movement_available",
                    False,
                )
            ),

        "movement_l1_pp":
            (
                float(
                    provider[
                        "movement_l1_pp"
                    ]
                )
                if (
                    available
                    and provider.get(
                        "movement_available"
                    )
                    and provider.get(
                        "movement_l1_pp"
                    )
                    is not None
                )
                else None
            ),

        "selected_move_pp":
            (
                selected_value(
                    provider.get(
                        "movement_pp"
                    ),
                    side,
                )
                if (
                    available
                    and provider.get(
                        "movement_available"
                    )
                )
                else None
            ),
    }

    return result


def market_model_state(
    feature,
    market,
):
    state = (
        feature[
            "models"
        ][market]
    )

    probability = {
        str(k):
            float(v)
        for k, v
        in state[
            "probability"
        ].items()
    }

    if market == "1X2":
        selection = (
            state.get(
                "selection"
            )
            or argmax_side(
                probability
            )
        )
    else:
        selection = (
            argmax_side(
                probability
            )
        )

    return (
        state,
        probability,
        selection,
    )


def actual_for_market(
    target,
    market,
):
    return {
        "1X2":
            target[
                "actual_1x2"
            ],

        "OU25":
            target[
                "actual_ou25"
            ],

        "BTTS":
            target[
                "actual_btts"
            ],
    }[market]


def build_long_rows(
    features,
    targets,
):
    target_by_match = {
        int(
            row["match_id"]
        ):
            row
        for row in targets
    }

    rows = []

    for feature in features:
        match_id = int(
            feature[
                "match_id"
            ]
        )

        target = (
            target_by_match.get(
                match_id
            )
        )

        if target is None:
            continue

        temporal = feature[
            "temporal"
        ]

        for market in MARKETS:
            (
                model_state,
                model_probability,
                selection,
            ) = market_model_state(
                feature,
                market,
            )

            actual = (
                actual_for_market(
                    target,
                    market,
                )
            )

            hit = int(
                selection
                == actual
            )

            model_support = (
                selected_value(
                    model_probability,
                    selection,
                )
            )

            market_state = (
                feature[
                    "markets"
                ][market]
            )

            consensus = (
                market_state.get(
                    "consensus"
                )
            )

            consensus_probability = (
                consensus.get(
                    "probability"
                )
                if consensus
                else None
            )

            consensus_support = (
                selected_value(
                    consensus_probability,
                    selection,
                )
            )

            consensus_margin = (
                top_margin(
                    consensus_probability
                )
                if consensus_probability
                else None
            )

            consensus_entropy = (
                normalized_entropy(
                    consensus_probability
                )
                if consensus_probability
                else None
            )

            providers = (
                market_state.get(
                    "providers",
                    {}
                )
            )

            api = provider_features(
                providers.get(
                    "api_football",
                    {},
                ),
                selection,
            )

            beton = provider_features(
                providers.get(
                    "beton_altenar",
                    {},
                ),
                selection,
            )

            oddspapi = (
                provider_features(
                    providers.get(
                        "oddspapi",
                        {},
                    ),
                    selection,
                )
            )

            cross_dispersion = None
            cross_range = None
            median_odds = None
            best_odds = None

            if consensus:
                cross_dispersion = (
                    consensus.get(
                        "mean_provider_dispersion_pp"
                    )
                )

                cross_range = (
                    consensus.get(
                        "mean_provider_range_pp"
                    )
                )

                median_odds = (
                    selected_value(
                        consensus.get(
                            "median_provider_odds"
                        ),
                        selection,
                    )
                )

                best_odds = (
                    selected_value(
                        consensus.get(
                            "best_available_odds"
                        ),
                        selection,
                    )
                )

            market_onehot = {
                "market_1x2":
                    float(
                        market == "1X2"
                    ),

                "market_ou25":
                    float(
                        market == "OU25"
                    ),

                "market_btts":
                    float(
                        market == "BTTS"
                    ),
            }

            model_age_key = {
                "1X2":
                    "x1_age_at_decision_hours",

                "OU25":
                    "ou25_age_at_decision_hours",

                "BTTS":
                    "btts_age_at_decision_hours",
            }[market]

            x = {
                **market_onehot,

                "model_support":
                    model_support,

                "model_margin":
                    top_margin(
                        model_probability
                    ),

                "model_entropy":
                    normalized_entropy(
                        model_probability
                    ),

                "hours_to_kickoff":
                    float(
                        feature[
                            "hours_to_kickoff"
                        ]
                    ),

                "model_state_span_hours":
                    float(
                        temporal[
                            "model_state_span_hours"
                        ]
                    ),

                "model_age_hours":
                    float(
                        temporal[
                            model_age_key
                        ]
                    ),

                "aligned_1h":
                    float(
                        temporal[
                            "aligned_1h"
                        ]
                    ),

                "aligned_3h":
                    float(
                        temporal[
                            "aligned_3h"
                        ]
                    ),

                "aligned_6h":
                    float(
                        temporal[
                            "aligned_6h"
                        ]
                    ),

                "aligned_12h":
                    float(
                        temporal[
                            "aligned_12h"
                        ]
                    ),

                # ------------------------------
                # Canonical market state
                # ------------------------------

                "market_available":
                    float(
                        market_state[
                            "available"
                        ]
                    ),

                "provider_count":
                    float(
                        market_state.get(
                            "provider_count",
                            0,
                        )
                    ),

                "capture_span_min":
                    market_state.get(
                        "capture_span_min"
                    ),

                "consensus_selected_support":
                    consensus_support,

                "consensus_margin":
                    consensus_margin,

                "consensus_entropy":
                    consensus_entropy,

                "model_consensus_gap":
                    (
                        model_support
                        - consensus_support
                        if consensus_support
                        is not None
                        else None
                    ),

                "median_selected_odds":
                    median_odds,

                "best_selected_odds":
                    best_odds,

                "cross_provider_dispersion_pp":
                    cross_dispersion,

                "cross_provider_range_pp":
                    cross_range,

                # ------------------------------
                # API
                # ------------------------------

                "api_available":
                    api[
                        "available"
                    ],

                "api_causal_available":
                    api[
                        "causal_available"
                    ],

                "api_stale":
                    api[
                        "stale"
                    ],

                "api_age_min":
                    api[
                        "age_min"
                    ],

                "api_selected_support":
                    api[
                        "selected_support"
                    ],

                "api_bookmaker_count":
                    api[
                        "bookmaker_count"
                    ],

                "api_median_overround":
                    api[
                        "median_overround"
                    ],

                "api_dispersion_pp":
                    api[
                        "dispersion_pp"
                    ],

                "api_movement_available":
                    api[
                        "movement_available"
                    ],

                "api_movement_l1_pp":
                    api[
                        "movement_l1_pp"
                    ],

                "api_selected_move_pp":
                    api[
                        "selected_move_pp"
                    ],

                "model_api_gap":
                    (
                        model_support
                        - api[
                            "selected_support"
                        ]
                        if api[
                            "selected_support"
                        ]
                        is not None
                        else None
                    ),

                # ------------------------------
                # BETON
                # ------------------------------

                "beton_available":
                    beton[
                        "available"
                    ],

                "beton_causal_available":
                    beton[
                        "causal_available"
                    ],

                "beton_stale":
                    beton[
                        "stale"
                    ],

                "beton_age_min":
                    beton[
                        "age_min"
                    ],

                "beton_selected_support":
                    beton[
                        "selected_support"
                    ],

                # ------------------------------
                # OddsPapi
                # ------------------------------

                "oddspapi_available":
                    oddspapi[
                        "available"
                    ],

                "oddspapi_causal_available":
                    oddspapi[
                        "causal_available"
                    ],

                "oddspapi_stale":
                    oddspapi[
                        "stale"
                    ],

                "oddspapi_age_min":
                    oddspapi[
                        "age_min"
                    ],

                "oddspapi_selected_support":
                    oddspapi[
                        "selected_support"
                    ],
            }

            rows.append(
                {
                    "match_id":
                        match_id,

                    "kickoff":
                        feature[
                            "kickoff"
                        ],

                    "decision_asof":
                        feature[
                            "decision_asof"
                        ],

                    "market":
                        market,

                    "selection":
                        selection,

                    "actual":
                        actual,

                    "hit":
                        hit,

                    "features":
                        x,
                }
            )

    return rows


# ============================================================
# FEATURE SETS
# ============================================================


MODEL_ONLY = (
    "market_1x2",
    "market_ou25",
    "market_btts",
    "model_support",
    "model_margin",
    "model_entropy",
    "hours_to_kickoff",
    "model_state_span_hours",
    "model_age_hours",
    "aligned_1h",
    "aligned_3h",
    "aligned_6h",
    "aligned_12h",
)


MODEL_MARKET = (
    *MODEL_ONLY,

    "market_available",
    "provider_count",
    "consensus_selected_support",
    "consensus_margin",
    "consensus_entropy",
    "model_consensus_gap",
    "median_selected_odds",
    "best_selected_odds",

    "api_available",
    "api_causal_available",
    "api_stale",
    "api_age_min",
    "api_selected_support",
    "api_bookmaker_count",
    "api_median_overround",
    "api_dispersion_pp",
    "model_api_gap",
)


FULL_ODDS = (
    *MODEL_MARKET,

    "capture_span_min",
    "cross_provider_dispersion_pp",
    "cross_provider_range_pp",

    "api_movement_available",
    "api_movement_l1_pp",
    "api_selected_move_pp",

    "beton_available",
    "beton_causal_available",
    "beton_stale",
    "beton_age_min",
    "beton_selected_support",

    "oddspapi_available",
    "oddspapi_causal_available",
    "oddspapi_stale",
    "oddspapi_age_min",
    "oddspapi_selected_support",
)


FEATURE_SETS = {
    "MODEL_ONLY":
        MODEL_ONLY,

    "MODEL_MARKET":
        MODEL_MARKET,

    "FULL_ODDS":
        FULL_ODDS,
}


# ============================================================
# WALK-FORWARD
# ============================================================


def make_folds(
    rows,
    n_folds=5,
    initial_fraction=0.40,
):
    match_kickoff = {}

    for row in rows:
        match_id = int(
            row["match_id"]
        )

        kickoff = row[
            "kickoff"
        ]

        match_kickoff[
            match_id
        ] = kickoff

    ordered = sorted(
        match_kickoff,
        key=lambda match_id: (
            match_kickoff[
                match_id
            ],
            match_id,
        ),
    )

    n = len(
        ordered
    )

    initial_n = max(
        1,
        int(
            n
            * initial_fraction
        ),
    )

    remaining = (
        n
        - initial_n
    )

    if remaining < n_folds:
        raise RuntimeError(
            "Not enough matches "
            "for walk-forward folds"
        )

    base = (
        remaining
        // n_folds
    )

    extra = (
        remaining
        % n_folds
    )

    folds = []

    start = initial_n

    for fold in range(
        n_folds
    ):
        size = (
            base
            + (
                1
                if fold < extra
                else 0
            )
        )

        end = (
            start
            + size
        )

        train_ids = set(
            ordered[:start]
        )

        valid_ids = set(
            ordered[
                start:end
            ]
        )

        folds.append(
            {
                "fold":
                    fold + 1,

                "train_ids":
                    train_ids,

                "valid_ids":
                    valid_ids,

                "train_matches":
                    len(
                        train_ids
                    ),

                "valid_matches":
                    len(
                        valid_ids
                    ),

                "train_last_kickoff":
                    match_kickoff[
                        ordered[
                            start - 1
                        ]
                    ],

                "valid_first_kickoff":
                    match_kickoff[
                        ordered[
                            start
                        ]
                    ],

                "valid_last_kickoff":
                    match_kickoff[
                        ordered[
                            end - 1
                        ]
                    ],
            }
        )

        start = end

    return folds


def matrix_from_rows(
    rows,
    feature_names,
):
    X = np.array(
        [
            [
                (
                    float(
                        row[
                            "features"
                        ].get(
                            feature
                        )
                    )
                    if row[
                        "features"
                    ].get(
                        feature
                    )
                    is not None
                    else np.nan
                )
                for feature
                in feature_names
            ]
            for row in rows
        ],
        dtype=float,
    )

    y = np.array(
        [
            int(
                row[
                    "hit"
                ]
            )
            for row in rows
        ],
        dtype=int,
    )

    return X, y


def model_pipeline():
    return Pipeline(
        [
            (
                "imputer",
                SimpleImputer(
                    strategy="median",
                    add_indicator=True,
                ),
            ),
            (
                "scaler",
                StandardScaler(),
            ),
            (
                "model",
                LogisticRegression(
                    C=1.0,
                    penalty="l2",
                    solver="lbfgs",
                    max_iter=3000,
                    random_state=42,
                ),
            ),
        ]
    )


# ============================================================
# METRICS
# ============================================================


def ece(
    y,
    p,
    bins=10,
):
    y = np.asarray(
        y,
        dtype=float,
    )

    p = np.asarray(
        p,
        dtype=float,
    )

    if not len(y):
        return None

    total = len(
        y
    )

    result = 0.0

    for i in range(
        bins
    ):
        lo = i / bins
        hi = (
            i + 1
        ) / bins

        if i == (
            bins - 1
        ):
            mask = (
                (p >= lo)
                & (p <= hi)
            )
        else:
            mask = (
                (p >= lo)
                & (p < hi)
            )

        n = int(
            mask.sum()
        )

        if not n:
            continue

        result += (
            n
            / total
            * abs(
                float(
                    p[
                        mask
                    ].mean()
                )
                - float(
                    y[
                        mask
                    ].mean()
                )
            )
        )

    return result


def metrics(
    rows,
    probability_field,
):
    if not rows:
        return {
            "n": 0,
        }

    y = np.array(
        [
            int(
                row[
                    "hit"
                ]
            )
            for row in rows
        ],
        dtype=int,
    )

    p = np.array(
        [
            float(
                row[
                    probability_field
                ]
            )
            for row in rows
        ],
        dtype=float,
    )

    p = np.clip(
        p,
        1e-9,
        1.0 - 1e-9,
    )

    result = {
        "n":
            len(rows),

        "hit_rate":
            float(
                y.mean()
            ),

        "mean_probability":
            float(
                p.mean()
            ),

        "logloss":
            float(
                log_loss(
                    y,
                    p,
                    labels=[
                        0,
                        1,
                    ],
                )
            ),

        "brier":
            float(
                np.mean(
                    (
                        p
                        - y
                    )
                    ** 2
                )
            ),

        "ece10":
            float(
                ece(
                    y,
                    p,
                    bins=10,
                )
            ),

        "accuracy_at_050":
            float(
                np.mean(
                    (
                        p >= 0.5
                    ).astype(
                        int
                    )
                    == y
                )
            ),
    }

    if len(
        np.unique(
            y
        )
    ) == 2:
        result[
            "auc"
        ] = float(
            roc_auc_score(
                y,
                p,
            )
        )

    else:
        result[
            "auc"
        ] = None

    return result


def selector_accuracy(
    rows,
    probability_field,
):
    by_match = defaultdict(
        list
    )

    for row in rows:
        by_match[
            int(
                row[
                    "match_id"
                ]
            )
        ].append(row)

    selected = []

    for match_id, group in (
        by_match.items()
    ):
        if len(group) != 3:
            continue

        winner = max(
            group,
            key=lambda row:
                (
                    float(
                        row[
                            probability_field
                        ]
                    ),
                    row[
                        "market"
                    ],
                ),
        )

        selected.append(
            winner
        )

    if not selected:
        return {
            "n": 0,
        }

    wins = sum(
        int(
            row[
                "hit"
            ]
        )
        for row in selected
    )

    markets = Counter(
        row[
            "market"
        ]
        for row in selected
    )

    return {
        "n":
            len(
                selected
            ),

        "wins":
            wins,

        "accuracy":
            wins
            / len(
                selected
            ),

        "selected_markets":
            dict(
                sorted(
                    markets.items()
                )
            ),
    }


# ============================================================
# RUN
# ============================================================


def run():
    freeze = verify_freeze()

    features = read_jsonl_gz(
        FEATURE_PATH
    )

    targets = read_jsonl_gz(
        TARGET_PATH
    )

    long_rows = build_long_rows(
        features,
        targets,
    )

    folds = make_folds(
        long_rows,
        n_folds=5,
        initial_fraction=0.40,
    )

    predictions = []

    fold_reports = []

    for fold in folds:
        train_rows = [
            row
            for row in long_rows
            if int(
                row[
                    "match_id"
                ]
            )
            in fold[
                "train_ids"
            ]
        ]

        valid_rows = [
            row
            for row in long_rows
            if int(
                row[
                    "match_id"
                ]
            )
            in fold[
                "valid_ids"
            ]
        ]

        fold_output = []

        for row in valid_rows:
            item = {
                "match_id":
                    row[
                        "match_id"
                    ],

                "kickoff":
                    row[
                        "kickoff"
                    ],

                "decision_asof":
                    row[
                        "decision_asof"
                    ],

                "market":
                    row[
                        "market"
                    ],

                "selection":
                    row[
                        "selection"
                    ],

                "actual":
                    row[
                        "actual"
                    ],

                "hit":
                    row[
                        "hit"
                    ],

                "fold":
                    fold[
                        "fold"
                    ],

                "model_support":
                    row[
                        "features"
                    ][
                        "model_support"
                    ],
            }

            fold_output.append(
                item
            )

        for variant, feature_names in (
            FEATURE_SETS.items()
        ):
            (
                X_train,
                y_train,
            ) = matrix_from_rows(
                train_rows,
                feature_names,
            )

            (
                X_valid,
                _,
            ) = matrix_from_rows(
                valid_rows,
                feature_names,
            )

            model = (
                model_pipeline()
            )

            model.fit(
                X_train,
                y_train,
            )

            p = model.predict_proba(
                X_valid
            )[:, 1]

            for item, probability in zip(
                fold_output,
                p,
            ):
                item[
                    f"p_{variant.lower()}"
                ] = float(
                    probability
                )

        predictions.extend(
            fold_output
        )

        fold_reports.append(
            {
                "fold":
                    fold[
                        "fold"
                    ],

                "train_matches":
                    fold[
                        "train_matches"
                    ],

                "valid_matches":
                    fold[
                        "valid_matches"
                    ],

                "train_rows":
                    len(
                        train_rows
                    ),

                "valid_rows":
                    len(
                        valid_rows
                    ),

                "train_last_kickoff":
                    fold[
                        "train_last_kickoff"
                    ],

                "valid_first_kickoff":
                    fold[
                        "valid_first_kickoff"
                    ],

                "valid_last_kickoff":
                    fold[
                        "valid_last_kickoff"
                    ],
            }
        )

    # --------------------------------------------------------
    # Metrics
    # --------------------------------------------------------

    report_variants = {}

    for variant in (
        FEATURE_SETS
    ):
        probability_field = (
            f"p_{variant.lower()}"
        )

        by_market = {}

        for market in MARKETS:
            subset = [
                row
                for row in predictions
                if row[
                    "market"
                ] == market
            ]

            by_market[
                market
            ] = metrics(
                subset,
                probability_field,
            )

        report_variants[
            variant
        ] = {
            "features":
                list(
                    FEATURE_SETS[
                        variant
                    ]
                ),

            "overall":
                metrics(
                    predictions,
                    probability_field,
                ),

            "by_market":
                by_market,

            "selector":
                selector_accuracy(
                    predictions,
                    probability_field,
                ),
        }

    # Raw specialist confidence baseline.
    support_baseline = {
        "overall":
            metrics(
                predictions,
                "model_support",
            ),

        "by_market": {
            market:
                metrics(
                    [
                        row
                        for row in predictions
                        if row[
                            "market"
                        ] == market
                    ],
                    "model_support",
                )
            for market in MARKETS
        },

        "selector":
            selector_accuracy(
                predictions,
                "model_support",
            ),
    }

    report = {
        "schema_version":
            1,

        "experiment":
            EXPERIMENT,

        "status":
            "HISTORICAL_WALK_FORWARD_OOF",

        "candidate_matrix_freeze":
            {
                "frozen_at":
                    freeze[
                        "frozen_at"
                    ],

                "features_sha256":
                    freeze[
                        "files"
                    ][
                        "features.jsonl.gz"
                    ][
                        "sha256"
                    ],

                "targets_sha256":
                    freeze[
                        "files"
                    ][
                        "targets.jsonl.gz"
                    ][
                        "sha256"
                    ],
            },

        "population":
            {
                "feature_matches":
                    len(
                        features
                    ),

                "settled_matches":
                    len(
                        targets
                    ),

                "long_rows":
                    len(
                        long_rows
                    ),

                "oof_rows":
                    len(
                        predictions
                    ),

                "oof_matches":
                    len({
                        int(
                            row[
                                "match_id"
                            ]
                        )
                        for row
                        in predictions
                    }),
            },

        "folds":
            fold_reports,

        "raw_model_support_baseline":
            support_baseline,

        "variants":
            report_variants,

        "scientific_contract":
            {
                "split":
                    (
                        "EXPANDING_"
                        "WALK_FORWARD"
                    ),

                "random_split":
                    False,

                "same_match_cross_fold":
                    False,

                "targets_used_as_features":
                    False,

                "feature_selection_from_oof_results":
                    False,

                "threshold_tuning":
                    False,

                "beton_required":
                    False,

                "oddspapi_required":
                    False,
            },
    }

    ROOT.mkdir(
        parents=True,
        exist_ok=True,
    )

    write_jsonl_gz(
        OOF_PATH,
        predictions,
    )

    REPORT_JSON.write_text(
        json.dumps(
            report,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )

    lines = [
        (
            "MAGICSCORE "
            "PREDICTABILITY ENGINE v2 "
            "— BASELINE v1"
        ),
        "=" * 100,
        "",
        (
            "HISTORICAL EXPANDING "
            "WALK-FORWARD OOF"
        ),
        (
            "NO RANDOM SPLIT / "
            "NO THRESHOLD TUNING"
        ),
        "",
        "POPULATION",
        (
            "Feature matches: "
            f"{len(features)}"
        ),
        (
            "Settled matches: "
            f"{len(targets)}"
        ),
        (
            "Long opportunities: "
            f"{len(long_rows)}"
        ),
        (
            "OOF matches: "
            f"{report['population']['oof_matches']}"
        ),
        (
            "OOF opportunities: "
            f"{len(predictions)}"
        ),
        "",
        "FOLDS",
    ]

    for fold in fold_reports:
        lines.append(
            (
                f"F{fold['fold']} "
                f"train="
                f"{fold['train_matches']} "
                f"valid="
                f"{fold['valid_matches']} "
                f"rows="
                f"{fold['valid_rows']}"
            )
        )

    def add_metrics(
        name,
        section,
    ):
        overall = section[
            "overall"
        ]

        lines.extend(
            [
                "",
                name,
                (
                    f"OVERALL "
                    f"N={overall['n']} "
                    f"HIT="
                    f"{overall['hit_rate']:.4f} "
                    f"LL="
                    f"{overall['logloss']:.5f} "
                    f"BR="
                    f"{overall['brier']:.5f} "
                    f"ECE="
                    f"{overall['ece10']:.5f} "
                    f"AUC="
                    f"{overall['auc']:.5f}"
                ),
            ]
        )

        for market in MARKETS:
            m = section[
                "by_market"
            ][market]

            lines.append(
                (
                    f"{market:<5} "
                    f"N={m['n']:<5} "
                    f"HIT="
                    f"{m['hit_rate']:.4f} "
                    f"LL="
                    f"{m['logloss']:.5f} "
                    f"BR="
                    f"{m['brier']:.5f} "
                    f"ECE="
                    f"{m['ece10']:.5f} "
                    f"AUC="
                    f"{m['auc']:.5f}"
                )
            )

        selector = section[
            "selector"
        ]

        lines.append(
            (
                "SELECTOR "
                f"N={selector['n']} "
                f"ACC="
                f"{selector['accuracy']:.4f} "
                f"MARKETS="
                f"{selector['selected_markets']}"
            )
        )

    add_metrics(
        "RAW MODEL SUPPORT BASELINE",
        support_baseline,
    )

    for variant in (
        "MODEL_ONLY",
        "MODEL_MARKET",
        "FULL_ODDS",
    ):
        add_metrics(
            variant,
            report_variants[
                variant
            ],
        )

    lines.extend(
        [
            "",
            "INTERPRETATION CONTRACT",
            (
                "Primary probability metrics: "
                "logloss / Brier / ECE."
            ),
            (
                "AUC measures ranking only; "
                "selector accuracy is secondary."
            ),
            (
                "No promotion or routing policy "
                "is chosen from this run."
            ),
        ]
    )

    REPORT_TXT.write_text(
        "\n".join(
            lines
        )
        + "\n",
        encoding="utf-8",
    )

    return report
