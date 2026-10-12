from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from predictions.services.model_arena.predictability_engine_v2_baseline import (
    FEATURE_PATH,
    TARGET_PATH,
    MARKETS,
    build_long_rows,
    make_folds,
    metrics,
    read_jsonl_gz,
    selector_accuracy,
    verify_freeze,
    write_jsonl_gz,
)


EXPERIMENT = (
    "predictability_engine_v2_"
    "marketwise_v1"
)

ROOT = Path(
    "artifacts/model_lab/"
    "predictability_engine_v2/"
    "marketwise_v1"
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


# ============================================================
# CROSS-MARKET FEATURES
# ============================================================


def _finite(value):
    if value is None:
        return None

    try:
        value = float(
            value
        )
    except (
        TypeError,
        ValueError,
    ):
        return None

    if not np.isfinite(
        value
    ):
        return None

    return value


def _relative(
    values,
    own_market,
):
    own = _finite(
        values.get(
            own_market
        )
    )

    valid = {
        market:
            _finite(value)
        for market, value
        in values.items()
        if _finite(value)
        is not None
    }

    if own is None:
        return {
            "rank":
                None,
            "gap_best_other":
                None,
            "gap_mean_other":
                None,
            "spread":
                None,
        }

    others = [
        value
        for market, value
        in valid.items()
        if market
        != own_market
    ]

    rank = (
        1
        + sum(
            value > own
            for market, value
            in valid.items()
            if market
            != own_market
        )
    )

    return {
        "rank":
            float(rank),

        "gap_best_other":
            (
                own
                - max(others)
                if others
                else None
            ),

        "gap_mean_other":
            (
                own
                - (
                    sum(others)
                    / len(others)
                )
                if others
                else None
            ),

        "spread":
            (
                max(
                    valid.values()
                )
                - min(
                    valid.values()
                )
                if len(valid) >= 2
                else None
            ),
    }


def augment_cross_market(
    rows,
):
    by_match = defaultdict(
        list
    )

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

        by_match[
            int(
                row[
                    "match_id"
                ]
            )
        ].append(row)

    output = []

    for match_id, group in (
        by_match.items()
    ):
        if len(group) != 3:
            continue

        by_market = {
            row[
                "market"
            ]:
                row
            for row in group
        }

        if set(
            by_market
        ) != set(
            MARKETS
        ):
            continue

        model_support = {
            market:
                by_market[
                    market
                ][
                    "features"
                ][
                    "model_support"
                ]
            for market in MARKETS
        }

        model_margin = {
            market:
                by_market[
                    market
                ][
                    "features"
                ][
                    "model_margin"
                ]
            for market in MARKETS
        }

        consensus_support = {
            market:
                by_market[
                    market
                ][
                    "features"
                ].get(
                    "consensus_selected_support"
                )
            for market in MARKETS
        }

        api_support = {
            market:
                by_market[
                    market
                ][
                    "features"
                ].get(
                    "api_selected_support"
                )
            for market in MARKETS
        }

        canonical_available = {
            market:
                float(
                    bool(
                        by_market[
                            market
                        ][
                            "features"
                        ].get(
                            "market_available"
                        )
                    )
                )
            for market in MARKETS
        }

        for market in MARKETS:
            row = by_market[
                market
            ]

            x = row[
                "features"
            ]

            # Absolute states of all specialists.
            for other in MARKETS:
                suffix = (
                    other
                    .lower()
                    .replace(
                        "1x2",
                        "x1",
                    )
                )

                x[
                    f"support_{suffix}"
                ] = (
                    model_support[
                        other
                    ]
                )

                x[
                    f"margin_{suffix}"
                ] = (
                    model_margin[
                        other
                    ]
                )

                x[
                    f"consensus_support_{suffix}"
                ] = (
                    consensus_support[
                        other
                    ]
                )

                x[
                    f"api_support_{suffix}"
                ] = (
                    api_support[
                        other
                    ]
                )

            rel = _relative(
                model_support,
                market,
            )

            x[
                "own_support_rank"
            ] = rel[
                "rank"
            ]

            x[
                "own_support_gap_best_other"
            ] = rel[
                "gap_best_other"
            ]

            x[
                "own_support_gap_mean_other"
            ] = rel[
                "gap_mean_other"
            ]

            x[
                "model_support_spread"
            ] = rel[
                "spread"
            ]

            rel = _relative(
                model_margin,
                market,
            )

            x[
                "own_margin_rank"
            ] = rel[
                "rank"
            ]

            x[
                "own_margin_gap_best_other"
            ] = rel[
                "gap_best_other"
            ]

            x[
                "model_margin_spread"
            ] = rel[
                "spread"
            ]

            rel = _relative(
                consensus_support,
                market,
            )

            x[
                "own_consensus_rank"
            ] = rel[
                "rank"
            ]

            x[
                "own_consensus_gap_best_other"
            ] = rel[
                "gap_best_other"
            ]

            x[
                "consensus_support_spread"
            ] = rel[
                "spread"
            ]

            rel = _relative(
                api_support,
                market,
            )

            x[
                "own_api_rank"
            ] = rel[
                "rank"
            ]

            x[
                "own_api_gap_best_other"
            ] = rel[
                "gap_best_other"
            ]

            x[
                "api_support_spread"
            ] = rel[
                "spread"
            ]

            x[
                "canonical_markets_available"
            ] = float(
                sum(
                    canonical_available.values()
                )
            )

            output.append(
                row
            )

    return output


# ============================================================
# FEATURE SETS
# ============================================================


OWN_MODEL = (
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


RELATIVE_MODEL = (
    *OWN_MODEL,

    "support_x1",
    "support_ou25",
    "support_btts",

    "margin_x1",
    "margin_ou25",
    "margin_btts",

    "own_support_rank",
    "own_support_gap_best_other",
    "own_support_gap_mean_other",
    "model_support_spread",

    "own_margin_rank",
    "own_margin_gap_best_other",
    "model_margin_spread",
)


RELATIVE_MARKET = (
    *RELATIVE_MODEL,

    # Own canonical market state.
    "market_available",
    "provider_count",

    "consensus_selected_support",
    "consensus_margin",
    "consensus_entropy",

    "model_consensus_gap",

    "median_selected_odds",
    "best_selected_odds",

    # API baseline.
    "api_available",
    "api_causal_available",
    "api_stale",
    "api_age_min",

    "api_selected_support",
    "api_bookmaker_count",
    "api_median_overround",
    "api_dispersion_pp",

    "model_api_gap",

    # Cross-market canonical state.
    "consensus_support_x1",
    "consensus_support_ou25",
    "consensus_support_btts",

    "api_support_x1",
    "api_support_ou25",
    "api_support_btts",

    "own_consensus_rank",
    "own_consensus_gap_best_other",
    "consensus_support_spread",

    "own_api_rank",
    "own_api_gap_best_other",
    "api_support_spread",

    "canonical_markets_available",
)


FEATURE_SETS = {
    "OWN_MODEL":
        OWN_MODEL,

    "RELATIVE_MODEL":
        RELATIVE_MODEL,

    "RELATIVE_MARKET":
        RELATIVE_MARKET,
}


# ============================================================
# MODEL
# ============================================================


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
# SELECTOR DIAGNOSTICS
# ============================================================


def selector_geometry(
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

    strata = {
        count: {
            "n": 0,
            "wins": 0,
        }
        for count in range(4)
    }

    for group in (
        by_match.values()
    ):
        if len(group) != 3:
            continue

        correct_count = sum(
            int(
                row[
                    "hit"
                ]
            )
            for row in group
        )

        selected = max(
            group,
            key=lambda row: (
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

        strata[
            correct_count
        ][
            "n"
        ] += 1

        strata[
            correct_count
        ][
            "wins"
        ] += int(
            selected[
                "hit"
            ]
        )

    result = {}

    for count, item in (
        strata.items()
    ):
        result[
            str(count)
        ] = {
            **item,

            "accuracy":
                (
                    item[
                        "wins"
                    ]
                    / item[
                        "n"
                    ]
                    if item[
                        "n"
                    ]
                    else None
                ),
        }

    return result


def fold_selector(
    rows,
    probability_field,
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

        score = selector_accuracy(
            subset,
            probability_field,
        )

        result.append(
            {
                "fold":
                    fold,
                **score,
            }
        )

    return result


# ============================================================
# RUN
# ============================================================


def run():
    freeze = verify_freeze()

    feature_rows = (
        read_jsonl_gz(
            FEATURE_PATH
        )
    )

    targets = read_jsonl_gz(
        TARGET_PATH
    )

    base_rows = build_long_rows(
        feature_rows,
        targets,
    )

    rows = augment_cross_market(
        base_rows
    )

    folds = make_folds(
        rows,
        n_folds=5,
        initial_fraction=0.40,
    )

    predictions = []

    for fold in folds:
        train = [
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

        valid = [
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

        output = {}

        for row in valid:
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

                "model_support":
                    row[
                        "features"
                    ][
                        "model_support"
                    ],
            }

        # Market-specific models.
        for market in MARKETS:
            train_market = [
                row
                for row in train
                if row[
                    "market"
                ] == market
            ]

            valid_market = [
                row
                for row in valid
                if row[
                    "market"
                ] == market
            ]

            y_train = np.array(
                [
                    int(
                        row[
                            "hit"
                        ]
                    )
                    for row
                    in train_market
                ],
                dtype=int,
            )

            prior = float(
                y_train.mean()
            )

            for row in valid_market:
                key = (
                    int(
                        row[
                            "match_id"
                        ]
                    ),
                    market,
                )

                output[
                    key
                ][
                    "p_market_prior"
                ] = prior

            for (
                variant,
                feature_names,
            ) in (
                FEATURE_SETS.items()
            ):
                (
                    X_train,
                    y_train,
                ) = matrix_from_rows(
                    train_market,
                    feature_names,
                )

                (
                    X_valid,
                    _,
                ) = matrix_from_rows(
                    valid_market,
                    feature_names,
                )

                model = pipeline()

                model.fit(
                    X_train,
                    y_train,
                )

                probabilities = (
                    model.predict_proba(
                        X_valid
                    )[:, 1]
                )

                for row, probability in zip(
                    valid_market,
                    probabilities,
                ):
                    key = (
                        int(
                            row[
                                "match_id"
                            ]
                        ),
                        market,
                    )

                    output[
                        key
                    ][
                        f"p_{variant.lower()}"
                    ] = float(
                        probability
                    )

        predictions.extend(
            sorted(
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
        )

    # ========================================================
    # REPORT
    # ========================================================

    probability_fields = {
        "RAW_SUPPORT":
            "model_support",

        "MARKET_PRIOR":
            "p_market_prior",

        "OWN_MODEL":
            "p_own_model",

        "RELATIVE_MODEL":
            "p_relative_model",

        "RELATIVE_MARKET":
            "p_relative_market",
    }

    report_variants = {}

    for name, field in (
        probability_fields.items()
    ):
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
                field,
            )

        report_variants[
            name
        ] = {
            "overall":
                metrics(
                    predictions,
                    field,
                ),

            "by_market":
                by_market,

            "selector":
                selector_accuracy(
                    predictions,
                    field,
                ),

            "selector_by_fold":
                fold_selector(
                    predictions,
                    field,
                ),

            "selector_geometry":
                selector_geometry(
                    predictions,
                    field,
                ),
        }

    report = {
        "schema_version": 1,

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

                "long_rows":
                    len(
                        rows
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

                "oof_rows":
                    len(
                        predictions
                    ),
            },

        "feature_sets": {
            key:
                list(value)
            for key, value
            in FEATURE_SETS.items()
        },

        "variants":
            report_variants,

        "scientific_contract":
            {
                "market_specific_models":
                    True,

                "same_walk_forward_geometry_as_baseline_v1":
                    True,

                "random_split":
                    False,

                "threshold_tuning":
                    False,

                "beton_used":
                    False,

                "oddspapi_used":
                    False,

                "targets_used_as_features":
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
            "— MARKETWISE v1"
        ),
        "=" * 104,
        "",
        (
            "3 MARKET-SPECIFIC LOGISTIC MODELS"
        ),
        (
            "EXPANDING WALK-FORWARD OOF / "
            "NO THRESHOLD TUNING"
        ),
        "",
        "POPULATION",
        (
            "Settled matches: "
            f"{len(targets)}"
        ),
        (
            "OOF matches: "
            f"{report['population']['oof_matches']}"
        ),
        (
            "OOF opportunities: "
            f"{len(predictions)}"
        ),
    ]

    for name in (
        "RAW_SUPPORT",
        "MARKET_PRIOR",
        "OWN_MODEL",
        "RELATIVE_MODEL",
        "RELATIVE_MARKET",
    ):
        section = (
            report_variants[
                name
            ]
        )

        overall = section[
            "overall"
        ]

        selector = section[
            "selector"
        ]

        lines.extend(
            [
                "",
                name,
                (
                    "OVERALL "
                    f"N={overall['n']} "
                    f"LL={overall['logloss']:.5f} "
                    f"BR={overall['brier']:.5f} "
                    f"ECE={overall['ece10']:.5f} "
                    f"AUC={overall['auc']:.5f}"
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
                    f"N={m['n']:<4} "
                    f"HIT={m['hit_rate']:.4f} "
                    f"LL={m['logloss']:.5f} "
                    f"BR={m['brier']:.5f} "
                    f"ECE={m['ece10']:.5f} "
                    f"AUC={m['auc']:.5f}"
                )
            )

        lines.append(
            (
                "SELECTOR "
                f"N={selector['n']} "
                f"W={selector['wins']} "
                f"ACC={selector['accuracy']:.4f} "
                f"MARKETS="
                f"{selector['selected_markets']}"
            )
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

        geometry = section[
            "selector_geometry"
        ]

        lines.append(
            (
                "ROUTING "
                f"1-CORRECT="
                f"{geometry['1']['wins']}/"
                f"{geometry['1']['n']} "
                f"({geometry['1']['accuracy']:.4f}) "
                f"2-CORRECT="
                f"{geometry['2']['wins']}/"
                f"{geometry['2']['n']} "
                f"({geometry['2']['accuracy']:.4f})"
            )
        )

    lines.extend(
        [
            "",
            "SCIENTIFIC CONTRACT",
            (
                "- separate model per market"
            ),
            (
                "- identical match-level "
                "walk-forward folds"
            ),
            (
                "- relative cross-market features "
                "are pre-decision only"
            ),
            (
                "- BETON/OddsPapi excluded from "
                "this historical baseline"
            ),
            (
                "- no cutoff / threshold search"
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
