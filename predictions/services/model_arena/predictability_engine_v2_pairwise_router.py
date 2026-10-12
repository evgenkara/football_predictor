from __future__ import annotations

import json
from collections import Counter, defaultdict
from itertools import combinations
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

from predictions.services.model_arena.predictability_engine_v2_baseline import (
    FEATURE_PATH,
    MARKETS,
    TARGET_PATH,
    build_long_rows,
    make_folds,
    read_jsonl_gz,
    verify_freeze,
    write_jsonl_gz,
)


EXPERIMENT = (
    "predictability_engine_v2_"
    "pairwise_router_v1"
)

ROOT = Path(
    "artifacts/model_lab/"
    "predictability_engine_v2/"
    "pairwise_router_v1"
)

OOF_PATH = (
    ROOT
    / "oof_predictions.jsonl.gz"
)

PAIR_PATH = (
    ROOT
    / "oof_pairwise.jsonl.gz"
)

REPORT_JSON = (
    ROOT
    / "report.json"
)

REPORT_TXT = (
    ROOT
    / "report.txt"
)


# ============================================================
# MARKET / SELECTION CONTEXT
# ============================================================


MARKET_FEATURES = (
    "market_id_x1",
    "market_id_ou25",
    "market_id_btts",
)


SELECTION_FEATURES = (
    "selection_x1_h",
    "selection_x1_d",
    "selection_x1_a",

    "selection_ou_over",
    "selection_ou_under",

    "selection_btts_yes",
    "selection_btts_no",
)


def context_features(
    row,
):
    market = row[
        "market"
    ]

    selection = str(
        row[
            "selection"
        ]
    ).upper()

    result = {
        "market_id_x1":
            float(
                market == "1X2"
            ),

        "market_id_ou25":
            float(
                market == "OU25"
            ),

        "market_id_btts":
            float(
                market == "BTTS"
            ),

        "selection_x1_h":
            float(
                market == "1X2"
                and selection == "H"
            ),

        "selection_x1_d":
            float(
                market == "1X2"
                and selection == "D"
            ),

        "selection_x1_a":
            float(
                market == "1X2"
                and selection == "A"
            ),

        "selection_ou_over":
            float(
                market == "OU25"
                and selection == "OVER"
            ),

        "selection_ou_under":
            float(
                market == "OU25"
                and selection == "UNDER"
            ),

        "selection_btts_yes":
            float(
                market == "BTTS"
                and selection == "YES"
            ),

        "selection_btts_no":
            float(
                market == "BTTS"
                and selection == "NO"
            ),
    }

    return result


def augment_context(
    rows,
):
    output = []

    for source in rows:
        row = {
            **source,

            "features":
                dict(
                    source[
                        "features"
                    ]
                ),
        }

        row[
            "features"
        ].update(
            context_features(
                row
            )
        )

        output.append(
            row
        )

    return output


# ============================================================
# FEATURE SETS
# ============================================================


PAIR_SUPPORT = (
    *MARKET_FEATURES,
    *SELECTION_FEATURES,

    "model_support",
    "model_margin",
    "model_entropy",
)


PAIR_TEMPORAL = (
    *PAIR_SUPPORT,

    "hours_to_kickoff",
    "model_state_span_hours",
    "model_age_hours",

    "aligned_1h",
    "aligned_3h",
    "aligned_6h",
    "aligned_12h",
)


PAIR_MARKET = (
    *PAIR_TEMPORAL,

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


FEATURE_SETS = {
    "PAIR_SUPPORT":
        PAIR_SUPPORT,

    "PAIR_TEMPORAL":
        PAIR_TEMPORAL,

    "PAIR_MARKET":
        PAIR_MARKET,
}


# ============================================================
# PAIRWISE MATRIX
# ============================================================


def value(
    row,
    feature,
):
    x = (
        row[
            "features"
        ].get(
            feature
        )
    )

    if x is None:
        return np.nan

    try:
        x = float(x)
    except (
        TypeError,
        ValueError,
    ):
        return np.nan

    if not np.isfinite(x):
        return np.nan

    return x


def diff_vector(
    left,
    right,
    feature_names,
):
    result = []

    for feature in feature_names:
        a = value(
            left,
            feature,
        )

        b = value(
            right,
            feature,
        )

        if (
            np.isnan(a)
            or np.isnan(b)
        ):
            result.append(
                np.nan
            )
        else:
            result.append(
                a - b
            )

    return result


def by_match_market(
    rows,
):
    result = defaultdict(
        dict
    )

    for row in rows:
        result[
            int(
                row[
                    "match_id"
                ]
            )
        ][
            row[
                "market"
            ]
        ] = row

    return result


def training_pairs(
    rows,
    feature_names,
):
    grouped = by_match_market(
        rows
    )

    X = []
    y = []

    counters = Counter()

    for match_id, markets in (
        grouped.items()
    ):
        if set(
            markets
        ) != set(
            MARKETS
        ):
            counters[
                "incomplete_match"
            ] += 1
            continue

        for left_market, right_market in (
            combinations(
                MARKETS,
                2,
            )
        ):
            left = markets[
                left_market
            ]

            right = markets[
                right_market
            ]

            left_hit = int(
                left[
                    "hit"
                ]
            )

            right_hit = int(
                right[
                    "hit"
                ]
            )

            if left_hit == right_hit:
                counters[
                    "tie_pair"
                ] += 1
                continue

            diff = diff_vector(
                left,
                right,
                feature_names,
            )

            label = int(
                left_hit
                > right_hit
            )

            # Symmetric augmentation.
            X.append(
                diff
            )
            y.append(
                label
            )

            X.append(
                [
                    (
                        -x
                        if not np.isnan(x)
                        else np.nan
                    )
                    for x in diff
                ]
            )
            y.append(
                1 - label
            )

            counters[
                "informative_pair"
            ] += 1

    return (
        np.asarray(
            X,
            dtype=float,
        ),
        np.asarray(
            y,
            dtype=int,
        ),
        counters,
    )


def pipeline():
    return Pipeline(
        [
            (
                "imputer",
                SimpleImputer(
                    strategy="median",
                    add_indicator=True,
                    keep_empty_features=True,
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
                    solver="lbfgs",
                    max_iter=3000,
                    random_state=42,
                ),
            ),
        ]
    )


# ============================================================
# INFERENCE
# ============================================================


def score_match(
    model,
    markets,
    feature_names,
):
    score = {
        market: 0.0
        for market in MARKETS
    }

    pair_probabilities = []

    for left_market, right_market in (
        combinations(
            MARKETS,
            2,
        )
    ):
        left = markets[
            left_market
        ]

        right = markets[
            right_market
        ]

        X = np.asarray(
            [
                diff_vector(
                    left,
                    right,
                    feature_names,
                )
            ],
            dtype=float,
        )

        p_left = float(
            model.predict_proba(
                X
            )[0, 1]
        )

        p_right = (
            1.0
            - p_left
        )

        score[
            left_market
        ] += p_left

        score[
            right_market
        ] += p_right

        pair_probabilities.append(
            {
                "left_market":
                    left_market,

                "right_market":
                    right_market,

                "p_left_better":
                    p_left,

                "left_hit":
                    int(
                        left[
                            "hit"
                        ]
                    ),

                "right_hit":
                    int(
                        right[
                            "hit"
                        ]
                    ),
            }
        )

    # Each market participates in two pairs.
    score = {
        market:
            value / 2.0
        for market, value
        in score.items()
    }

    return (
        score,
        pair_probabilities,
    )


# ============================================================
# METRICS
# ============================================================


def selector_metrics(
    rows,
    field,
):
    grouped = by_match_market(
        rows
    )

    wins = 0
    markets = Counter()
    geometry = {
        0: [0, 0],
        1: [0, 0],
        2: [0, 0],
        3: [0, 0],
    }

    for match_id, items in (
        grouped.items()
    ):
        if set(
            items
        ) != set(
            MARKETS
        ):
            continue

        correct_count = sum(
            int(
                row[
                    "hit"
                ]
            )
            for row in items.values()
        )

        selected = max(
            items.values(),
            key=lambda row: (
                float(
                    row[
                        field
                    ]
                ),
                row[
                    "market"
                ],
            ),
        )

        hit = int(
            selected[
                "hit"
            ]
        )

        wins += hit

        markets[
            selected[
                "market"
            ]
        ] += 1

        geometry[
            correct_count
        ][0] += hit

        geometry[
            correct_count
        ][1] += 1

    n = sum(
        geometry[
            count
        ][1]
        for count in geometry
    )

    return {
        "n":
            n,

        "wins":
            wins,

        "accuracy":
            (
                wins / n
                if n
                else None
            ),

        "selected_markets":
            dict(
                sorted(
                    markets.items()
                )
            ),

        "geometry": {
            str(count): {
                "wins":
                    values[0],

                "n":
                    values[1],

                "accuracy":
                    (
                        values[0]
                        / values[1]
                        if values[1]
                        else None
                    ),
            }
            for count, values
            in geometry.items()
        },
    }


def selector_by_fold(
    rows,
    field,
):
    result = []

    folds = sorted({
        int(
            row[
                "fold"
            ]
        )
        for row in rows
    })

    for fold in folds:
        subset = [
            row
            for row in rows
            if int(
                row[
                    "fold"
                ]
            ) == fold
        ]

        metric = selector_metrics(
            subset,
            field,
        )

        result.append(
            {
                "fold":
                    fold,

                "n":
                    metric[
                        "n"
                    ],

                "wins":
                    metric[
                        "wins"
                    ],

                "accuracy":
                    metric[
                        "accuracy"
                    ],
            }
        )

    return result


def pair_metrics(
    pair_rows,
    field,
):
    informative = [
        row
        for row in pair_rows
        if row[
            "left_hit"
        ]
        != row[
            "right_hit"
        ]
    ]

    if not informative:
        return {
            "n": 0,
        }

    y = np.asarray(
        [
            int(
                row[
                    "left_hit"
                ]
                > row[
                    "right_hit"
                ]
            )
            for row in informative
        ],
        dtype=int,
    )

    p = np.asarray(
        [
            float(
                row[
                    field
                ]
            )
            for row in informative
        ],
        dtype=float,
    )

    p = np.clip(
        p,
        1e-9,
        1.0 - 1e-9,
    )

    return {
        "n":
            len(
                informative
            ),

        "accuracy":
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
                        p - y
                    )
                    ** 2
                )
            ),

        "auc":
            (
                float(
                    roc_auc_score(
                        y,
                        p,
                    )
                )
                if len(
                    np.unique(y)
                ) == 2
                else None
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

    base_rows = build_long_rows(
        features,
        targets,
    )

    rows = augment_context(
        base_rows
    )

    folds = make_folds(
        rows,
        n_folds=5,
        initial_fraction=0.40,
    )

    output = {}

    pair_output = []

    training_report = []

    for fold in folds:
        train_rows = [
            row
            for row in rows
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
            for row in rows
            if int(
                row[
                    "match_id"
                ]
            )
            in fold[
                "valid_ids"
            ]
        ]

        train_grouped = (
            by_match_market(
                train_rows
            )
        )

        valid_grouped = (
            by_match_market(
                valid_rows
            )
        )

        # Prepare output rows once.
        for row in valid_rows:
            key = (
                int(
                    row[
                        "match_id"
                    ]
                ),
                row[
                    "market"
                ],
            )

            output[
                key
            ] = {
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

                "raw_support":
                    float(
                        row[
                            "features"
                        ][
                            "model_support"
                        ]
                    ),
            }

        fold_training = {
            "fold":
                fold[
                    "fold"
                ],

            "train_matches":
                len(
                    train_grouped
                ),

            "valid_matches":
                len(
                    valid_grouped
                ),

            "variants":
                {},
        }

        for (
            variant,
            feature_names,
        ) in (
            FEATURE_SETS.items()
        ):
            (
                X_train,
                y_train,
                counters,
            ) = training_pairs(
                train_rows,
                feature_names,
            )

            if not len(
                y_train
            ):
                raise RuntimeError(
                    f"No training pairs "
                    f"for fold={fold['fold']} "
                    f"variant={variant}"
                )

            model = pipeline()

            model.fit(
                X_train,
                y_train,
            )

            fold_training[
                "variants"
            ][variant] = {
                "training_rows":
                    int(
                        len(
                            y_train
                        )
                    ),

                "informative_pairs_before_symmetry":
                    int(
                        counters[
                            "informative_pair"
                        ]
                    ),

                "tie_pairs":
                    int(
                        counters[
                            "tie_pair"
                        ]
                    ),
            }

            field = (
                "rank_"
                + variant.lower()
            )

            for match_id, markets in (
                valid_grouped.items()
            ):
                if set(
                    markets
                ) != set(
                    MARKETS
                ):
                    continue

                (
                    scores,
                    pair_probs,
                ) = score_match(
                    model,
                    markets,
                    feature_names,
                )

                for market in MARKETS:
                    key = (
                        match_id,
                        market,
                    )

                    output[
                        key
                    ][field] = float(
                        scores[
                            market
                        ]
                    )

                for pair in pair_probs:
                    pair_output.append(
                        {
                            "match_id":
                                match_id,

                            "kickoff":
                                markets[
                                    pair[
                                        "left_market"
                                    ]
                                ][
                                    "kickoff"
                                ],

                            "fold":
                                fold[
                                    "fold"
                                ],

                            "variant":
                                variant,

                            **pair,
                        }
                    )

        training_report.append(
            fold_training
        )

    predictions = sorted(
        output.values(),
        key=lambda row: (
            row[
                "kickoff"
            ],
            int(
                row[
                    "match_id"
                ]
            ),
            row[
                "market"
            ],
        ),
    )

    # --------------------------------------------------------
    # Report
    # --------------------------------------------------------

    variants = {
        "RAW_SUPPORT":
            "raw_support",

        "PAIR_SUPPORT":
            "rank_pair_support",

        "PAIR_TEMPORAL":
            "rank_pair_temporal",

        "PAIR_MARKET":
            "rank_pair_market",
    }

    report_variants = {}

    for name, field in (
        variants.items()
    ):
        selector = selector_metrics(
            predictions,
            field,
        )

        result = {
            "selector":
                selector,

            "selector_by_fold":
                selector_by_fold(
                    predictions,
                    field,
                ),
        }

        if name != (
            "RAW_SUPPORT"
        ):
            pair_field = (
                "p_left_better"
            )

            subset = [
                row
                for row in pair_output
                if row[
                    "variant"
                ] == name
            ]

            result[
                "pairwise"
            ] = pair_metrics(
                subset,
                pair_field,
            )

        report_variants[
            name
        ] = result

    report = {
        "schema_version":
            1,

        "experiment":
            EXPERIMENT,

        "status":
            "HISTORICAL_WALK_FORWARD_OOF",

        "freeze":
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
                "settled_matches":
                    len(
                        targets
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

                "oof_market_rows":
                    len(
                        predictions
                    ),
            },

        "training":
            training_report,

        "feature_sets": {
            name:
                list(features)
            for name, features
            in FEATURE_SETS.items()
        },

        "variants":
            report_variants,

        "scientific_contract":
            {
                "objective":
                    (
                        "DIRECT_PAIRWISE_"
                        "MARKET_RANKING"
                    ),

                "rank_score_is_p_hit":
                    False,

                "ties_used_for_training":
                    False,

                "symmetric_augmentation":
                    True,

                "same_walk_forward_folds":
                    True,

                "random_split":
                    False,

                "threshold_tuning":
                    False,

                "beton_used":
                    False,

                "oddspapi_used":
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

    write_jsonl_gz(
        PAIR_PATH,
        pair_output,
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
            "— PAIRWISE ROUTER v1"
        ),
        "=" * 106,
        "",
        (
            "DIRECT MARKET RANKING / "
            "EXPANDING WALK-FORWARD OOF"
        ),
        (
            "RANK_SCORE IS NOT P(HIT)"
        ),
        (
            "NO RANDOM SPLIT / "
            "NO THRESHOLD TUNING"
        ),
        "",
        (
            "Settled matches: "
            f"{len(targets)}"
        ),
        (
            "OOF matches: "
            f"{report['population']['oof_matches']}"
        ),
        "",
        "TRAINING PAIRS",
    ]

    for fold in (
        training_report
    ):
        text = [
            (
                f"F{fold['fold']} "
                f"train_matches="
                f"{fold['train_matches']}"
            )
        ]

        for variant in (
            "PAIR_SUPPORT",
            "PAIR_TEMPORAL",
            "PAIR_MARKET",
        ):
            v = (
                fold[
                    "variants"
                ][variant]
            )

            text.append(
                (
                    f"{variant}="
                    f"{v['informative_pairs_before_symmetry']}"
                )
            )

        lines.append(
            " | ".join(
                text
            )
        )

    for name in (
        "RAW_SUPPORT",
        "PAIR_SUPPORT",
        "PAIR_TEMPORAL",
        "PAIR_MARKET",
    ):
        section = (
            report_variants[
                name
            ]
        )

        selector = section[
            "selector"
        ]

        geometry = selector[
            "geometry"
        ]

        lines.extend(
            [
                "",
                name,
                (
                    "SELECTOR "
                    f"N={selector['n']} "
                    f"W={selector['wins']} "
                    f"ACC="
                    f"{selector['accuracy']:.4f} "
                    f"MARKETS="
                    f"{selector['selected_markets']}"
                ),
            ]
        )

        fold_text = " ".join(
            (
                f"F{x['fold']}="
                f"{x['accuracy']:.4f}"
            )
            for x in section[
                "selector_by_fold"
            ]
        )

        lines.append(
            "FOLDS "
            + fold_text
        )

        lines.append(
            (
                "ROUTING "
                "1-CORRECT="
                f"{geometry['1']['wins']}/"
                f"{geometry['1']['n']} "
                f"({geometry['1']['accuracy']:.4f}) "
                "2-CORRECT="
                f"{geometry['2']['wins']}/"
                f"{geometry['2']['n']} "
                f"({geometry['2']['accuracy']:.4f})"
            )
        )

        if name != (
            "RAW_SUPPORT"
        ):
            pair = section[
                "pairwise"
            ]

            lines.append(
                (
                    "PAIRWISE "
                    f"N={pair['n']} "
                    f"ACC="
                    f"{pair['accuracy']:.4f} "
                    f"LL="
                    f"{pair['logloss']:.5f} "
                    f"BR="
                    f"{pair['brier']:.5f} "
                    f"AUC="
                    f"{pair['auc']:.5f}"
                )
            )

    lines.extend(
        [
            "",
            "SCIENTIFIC CONTRACT",
            (
                "- only informative hit-different "
                "pairs train the ranker"
            ),
            (
                "- every informative pair is "
                "symmetrically augmented"
            ),
            (
                "- match-level folds are identical "
                "to earlier OOF experiments"
            ),
            (
                "- rank_score is ordering evidence, "
                "not calibrated P(hit)"
            ),
            (
                "- no routing threshold chosen here"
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
