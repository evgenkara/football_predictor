from __future__ import annotations

import json
import math
from collections import defaultdict
from pathlib import Path

import numpy as np

from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import log_loss
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from predictions.services.model_arena.predictability_engine_v2_baseline import (
    FEATURE_PATH,
    TARGET_PATH,
    make_folds,
    read_jsonl_gz,
    verify_freeze,
    write_jsonl_gz,
)

from predictions.services.model_arena.predictability_engine_v2_pairwise_router_v3 import (
    CONTEXT_PATH,
    verify_context,
)


EXPERIMENT = (
    "specialist_context_residual_v1"
)

ROOT = Path(
    "artifacts/model_lab/"
    "predictability_engine_v2/"
    "specialist_context_residual_v1"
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


OUTCOMES = {
    "1X2":
        (
            "H",
            "D",
            "A",
        ),

    "OU25":
        (
            "OVER",
            "UNDER",
        ),

    "BTTS":
        (
            "YES",
            "NO",
        ),
}


TARGET_FIELDS = {
    "1X2":
        "actual_1x2",

    "OU25":
        "actual_ou25",

    "BTTS":
        "actual_btts",
}


# ============================================================
# CONTEXT FEATURE SETS
# ============================================================


CONTEXT_FEATURES = {
    "1X2": (
        "matchup.elo_diff",
        "matchup.elo_expected_home",
        "matchup.ppg10_diff",
        "matchup.venue_ppg10_diff",
        "matchup.goal_diff10_gap",
        "matchup.recent_draw_propensity",
        "matchup.rest_days_diff",
        "matchup.matches_7d_diff",
        "competition.tournament_home_win_50",
        "competition.tournament_draw_50",
        "competition.tournament_away_win_50",
        "competition.season_draw_rate",
    ),

    "OU25": (
        "matchup.recent_total_goals_proxy",
        "matchup.recent_over25_propensity",
        "matchup.home_attack_vs_away_defence",
        "matchup.away_attack_vs_home_defence",
        "team.home_total_goals_10",
        "team.away_total_goals_10",
        "team.home_over25_10",
        "team.away_over25_10",
        "competition.tournament_goals_50",
        "competition.tournament_over25_50",
        "competition.season_goals_per_match",
        "competition.season_over25_rate",
    ),

    "BTTS": (
        "matchup.recent_btts_propensity",
        "matchup.recent_total_goals_proxy",
        "matchup.home_attack_vs_away_defence",
        "matchup.away_attack_vs_home_defence",
        "team.home_gf_10",
        "team.home_ga_10",
        "team.away_gf_10",
        "team.away_ga_10",
        "team.home_btts_10",
        "team.away_btts_10",
        "competition.tournament_btts_50",
        "competition.season_btts_rate",
    ),
}


# ============================================================
# HELPERS
# ============================================================


def nested(
    row,
    path,
):
    value = row

    for part in path.split("."):
        if value is None:
            return None

        value = value.get(
            part
        )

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

    if not math.isfinite(
        value
    ):
        return None

    return value


def normalized_probability(
    probability,
    outcomes,
):
    result = {
        outcome:
            max(
                1e-9,
                float(
                    probability[
                        outcome
                    ]
                ),
            )
        for outcome in outcomes
    }

    total = sum(
        result.values()
    )

    return {
        outcome:
            value / total
        for outcome, value
        in result.items()
    }


def base_vector(
    probability,
    outcomes,
):
    p = normalized_probability(
        probability,
        outcomes,
    )

    return [
        math.log(
            max(
                p[outcome],
                1e-9,
            )
        )
        for outcome in outcomes
    ]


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
# METRICS
# ============================================================


def market_metrics(
    rows,
    field,
    outcomes,
):
    if not rows:
        return {
            "n": 0,
        }

    y = [
        row[
            "actual"
        ]
        for row in rows
    ]

    matrix = np.asarray(
        [
            [
                float(
                    row[
                        field
                    ][outcome]
                )
                for outcome
                in outcomes
            ]
            for row in rows
        ],
        dtype=float,
    )

    matrix = np.clip(
        matrix,
        1e-9,
        1.0,
    )

    matrix = (
        matrix
        / matrix.sum(
            axis=1,
            keepdims=True,
        )
    )

    labels = list(
        outcomes
    )

    actual_index = np.asarray(
        [
            labels.index(
                actual
            )
            for actual in y
        ],
        dtype=int,
    )

    predicted_index = (
        matrix.argmax(
            axis=1
        )
    )

    onehot = np.zeros_like(
        matrix
    )

    onehot[
        np.arange(
            len(rows)
        ),
        actual_index,
    ] = 1.0

    brier = float(
        np.mean(
            np.sum(
                (
                    matrix
                    - onehot
                )
                ** 2,
                axis=1,
            )
        )
    )

    return {
        "n":
            len(rows),

        "accuracy":
            float(
                np.mean(
                    predicted_index
                    == actual_index
                )
            ),

        "logloss":
            float(
                log_loss(
                    y,
                    matrix,
                    labels=labels,
                )
            ),

        "brier":
            brier,
    }


def fold_metrics(
    rows,
    field,
    outcomes,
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

        result.append(
            {
                "fold":
                    fold,

                **market_metrics(
                    subset,
                    field,
                    outcomes,
                ),
            }
        )

    return result


# ============================================================
# BUILD DATASET
# ============================================================


def build_dataset():
    features = read_jsonl_gz(
        FEATURE_PATH
    )

    targets = read_jsonl_gz(
        TARGET_PATH
    )

    contexts = read_jsonl_gz(
        CONTEXT_PATH
    )

    target_by_match = {
        int(
            row[
                "match_id"
            ]
        ):
            row
        for row in targets
    }

    context_by_match = {
        int(
            row[
                "match_id"
            ]
        ):
            row
        for row in contexts
    }

    settled_features = [
        row
        for row in features
        if int(
            row[
                "match_id"
            ]
        )
        in target_by_match
    ]

    if len(
        settled_features
    ) != len(
        targets
    ):
        raise RuntimeError(
            "Settled population mismatch"
        )

    rows = []

    for feature in settled_features:
        match_id = int(
            feature[
                "match_id"
            ]
        )

        target = target_by_match[
            match_id
        ]

        context = context_by_match[
            match_id
        ]

        for market in (
            "1X2",
            "OU25",
            "BTTS",
        ):
            outcomes = (
                OUTCOMES[
                    market
                ]
            )

            probability = (
                feature[
                    "models"
                ][market][
                    "probability"
                ]
            )

            probability = (
                normalized_probability(
                    probability,
                    outcomes,
                )
            )

            actual = target[
                TARGET_FIELDS[
                    market
                ]
            ]

            if actual not in outcomes:
                raise RuntimeError(
                    "Unexpected target "
                    f"match={match_id} "
                    f"market={market} "
                    f"actual={actual}"
                )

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

                    "actual":
                        actual,

                    "baseline_probability":
                        probability,

                    "context":
                        context,
                }
            )

    return rows


# ============================================================
# MATRIX
# ============================================================


def feature_matrix(
    rows,
    *,
    market,
    with_context,
):
    outcomes = (
        OUTCOMES[
            market
        ]
    )

    names = [
        f"logp_{outcome}"
        for outcome in outcomes
    ]

    if with_context:
        names.extend(
            CONTEXT_FEATURES[
                market
            ]
        )

    matrix = []

    for row in rows:
        values = base_vector(
            row[
                "baseline_probability"
            ],
            outcomes,
        )

        if with_context:
            values.extend(
                [
                    nested(
                        row[
                            "context"
                        ],
                        path,
                    )
                    for path
                    in CONTEXT_FEATURES[
                        market
                    ]
                ]
            )

        matrix.append(
            [
                (
                    np.nan
                    if value is None
                    else float(value)
                )
                for value in values
            ]
        )

    return (
        np.asarray(
            matrix,
            dtype=float,
        ),
        names,
    )


# ============================================================
# RUN
# ============================================================


def run():
    freeze = verify_freeze()
    context_report = (
        verify_context()
    )

    rows = build_dataset()

    # One row per match is enough to create the
    # same chronological match folds used earlier.
    fold_source = []

    seen = set()

    for row in rows:
        match_id = int(
            row[
                "match_id"
            ]
        )

        if match_id in seen:
            continue

        seen.add(
            match_id
        )

        fold_source.append(
            {
                "match_id":
                    match_id,

                "kickoff":
                    row[
                        "kickoff"
                    ],
            }
        )

    folds = make_folds(
        fold_source,
        n_folds=5,
        initial_fraction=0.40,
    )

    output = []

    training = []

    for fold in folds:
        train_ids = (
            fold[
                "train_ids"
            ]
        )

        valid_ids = (
            fold[
                "valid_ids"
            ]
        )

        fold_training = {
            "fold":
                fold[
                    "fold"
                ],

            "train_matches":
                len(
                    train_ids
                ),

            "valid_matches":
                len(
                    valid_ids
                ),

            "markets":
                {},
        }

        for market in (
            "1X2",
            "OU25",
            "BTTS",
        ):
            outcomes = (
                OUTCOMES[
                    market
                ]
            )

            train_rows = [
                row
                for row in rows
                if (
                    row[
                        "market"
                    ] == market
                    and int(
                        row[
                            "match_id"
                        ]
                    )
                    in train_ids
                )
            ]

            valid_rows = [
                row
                for row in rows
                if (
                    row[
                        "market"
                    ] == market
                    and int(
                        row[
                            "match_id"
                        ]
                    )
                    in valid_ids
                )
            ]

            y_train = [
                row[
                    "actual"
                ]
                for row in train_rows
            ]

            (
                X_base,
                base_names,
            ) = feature_matrix(
                train_rows,
                market=market,
                with_context=False,
            )

            (
                X_base_valid,
                _,
            ) = feature_matrix(
                valid_rows,
                market=market,
                with_context=False,
            )

            (
                X_context,
                context_names,
            ) = feature_matrix(
                train_rows,
                market=market,
                with_context=True,
            )

            (
                X_context_valid,
                _,
            ) = feature_matrix(
                valid_rows,
                market=market,
                with_context=True,
            )

            residual = pipeline()

            residual.fit(
                X_base,
                y_train,
            )

            context_model = (
                pipeline()
            )

            context_model.fit(
                X_context,
                y_train,
            )

            p_residual = (
                residual.predict_proba(
                    X_base_valid
                )
            )

            p_context = (
                context_model.predict_proba(
                    X_context_valid
                )
            )

            residual_classes = list(
                residual[
                    "model"
                ].classes_
            )

            context_classes = list(
                context_model[
                    "model"
                ].classes_
            )

            for idx, row in enumerate(
                valid_rows
            ):
                residual_probability = {
                    outcome:
                        float(
                            p_residual[
                                idx,
                                residual_classes.index(
                                    outcome
                                ),
                            ]
                        )
                    for outcome in outcomes
                }

                context_probability = {
                    outcome:
                        float(
                            p_context[
                                idx,
                                context_classes.index(
                                    outcome
                                ),
                            ]
                        )
                    for outcome in outcomes
                }

                output.append(
                    {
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
                            market,

                        "actual":
                            row[
                                "actual"
                            ],

                        "fold":
                            fold[
                                "fold"
                            ],

                        "baseline_probability":
                            row[
                                "baseline_probability"
                            ],

                        "residual_probability":
                            residual_probability,

                        "context_probability":
                            context_probability,
                    }
                )

            fold_training[
                "markets"
            ][market] = {
                "train_n":
                    len(
                        train_rows
                    ),

                "valid_n":
                    len(
                        valid_rows
                    ),

                "baseline_features":
                    len(
                        base_names
                    ),

                "context_features":
                    len(
                        context_names
                    ),
            }

        training.append(
            fold_training
        )

    output.sort(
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
        )
    )

    report_markets = {}

    for market in (
        "1X2",
        "OU25",
        "BTTS",
    ):
        market_rows = [
            row
            for row in output
            if row[
                "market"
            ] == market
        ]

        outcomes = (
            OUTCOMES[
                market
            ]
        )

        variants = {
            "BASELINE":
                "baseline_probability",

            "BASE_RESIDUAL":
                "residual_probability",

            "BASE_CONTEXT":
                "context_probability",
        }

        section = {}

        for name, field in (
            variants.items()
        ):
            section[
                name
            ] = {
                "overall":
                    market_metrics(
                        market_rows,
                        field,
                        outcomes,
                    ),

                "folds":
                    fold_metrics(
                        market_rows,
                        field,
                        outcomes,
                    ),
            }

        residual_ll = (
            section[
                "BASE_RESIDUAL"
            ][
                "overall"
            ][
                "logloss"
            ]
        )

        context_ll = (
            section[
                "BASE_CONTEXT"
            ][
                "overall"
            ][
                "logloss"
            ]
        )

        residual_br = (
            section[
                "BASE_RESIDUAL"
            ][
                "overall"
            ][
                "brier"
            ]
        )

        context_br = (
            section[
                "BASE_CONTEXT"
            ][
                "overall"
            ][
                "brier"
            ]
        )

        improved_folds_ll = 0

        residual_fold = {
            row[
                "fold"
            ]:
                row
            for row in section[
                "BASE_RESIDUAL"
            ][
                "folds"
            ]
        }

        for row in section[
            "BASE_CONTEXT"
        ][
            "folds"
        ]:
            if (
                row[
                    "logloss"
                ]
                < residual_fold[
                    row[
                        "fold"
                    ]
                ][
                    "logloss"
                ]
            ):
                improved_folds_ll += 1

        section[
            "CONTEXT_DELTA"
        ] = {
            "logloss_vs_residual":
                context_ll
                - residual_ll,

            "brier_vs_residual":
                context_br
                - residual_br,

            "improved_folds_logloss":
                improved_folds_ll,

            "candidate_signal":
                (
                    context_ll
                    < residual_ll
                    and context_br
                    < residual_br
                    and improved_folds_ll
                    >= 3
                ),
        }

        report_markets[
            market
        ] = section

    report = {
        "schema_version":
            1,

        "experiment":
            EXPERIMENT,

        "status":
            "HISTORICAL_WALK_FORWARD_OOF",

        "population": {
            "settled_matches":
                933,

            "oof_matches":
                len({
                    int(
                        row[
                            "match_id"
                        ]
                    )
                    for row
                    in output
                }),

            "oof_market_rows":
                len(
                    output
                ),
        },

        "input": {
            "candidate_freeze_at":
                freeze[
                    "frozen_at"
                ],

            "match_context_sha256":
                context_report[
                    "output"
                ][
                    "sha256"
                ],
        },

        "training":
            training,

        "markets":
            report_markets,

        "scientific_contract": {
            "objective":
                "SPECIALIST_OUTCOME_PROBABILITY",

            "baseline_recalibration_control":
                True,

            "context_tested_incrementally":
                True,

            "same_walk_forward_geometry":
                True,

            "random_split":
                False,

            "hyperparameter_tuning":
                False,

            "threshold_tuning":
                False,

            "context_candidate_gate":
                (
                    "LL better than residual + "
                    "Brier better than residual + "
                    "LL improvement >=3/5 folds"
                ),
        },
    }

    ROOT.mkdir(
        parents=True,
        exist_ok=True,
    )

    write_jsonl_gz(
        OOF_PATH,
        output,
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
            "SPECIALIST CONTEXT RESIDUAL v1"
        ),
        "=" * 104,
        "",
        (
            "OUTCOME MODELS, NOT ROUTING"
        ),
        (
            "EXPANDING WALK-FORWARD OOF / "
            "NO HYPERPARAMETER TUNING"
        ),
        "",
        (
            "BASELINE      = frozen specialist"
        ),
        (
            "BASE_RESIDUAL = probability recalibration"
        ),
        (
            "BASE_CONTEXT  = recalibration + Match Context"
        ),
        "",
        (
            f"OOF matches: "
            f"{report['population']['oof_matches']}"
        ),
    ]

    for market in (
        "1X2",
        "OU25",
        "BTTS",
    ):
        section = (
            report_markets[
                market
            ]
        )

        lines.extend(
            [
                "",
                "=" * 80,
                market,
                "=" * 80,
            ]
        )

        for name in (
            "BASELINE",
            "BASE_RESIDUAL",
            "BASE_CONTEXT",
        ):
            overall = (
                section[
                    name
                ][
                    "overall"
                ]
            )

            lines.append(
                (
                    f"{name:<14} "
                    f"N={overall['n']} "
                    f"ACC={overall['accuracy']:.4f} "
                    f"LL={overall['logloss']:.5f} "
                    f"BR={overall['brier']:.5f}"
                )
            )

            fold_text = " ".join(
                (
                    f"F{x['fold']}="
                    f"{x['logloss']:.5f}"
                )
                for x in section[
                    name
                ][
                    "folds"
                ]
            )

            lines.append(
                "  LL FOLDS "
                + fold_text
            )

        delta = (
            section[
                "CONTEXT_DELTA"
            ]
        )

        lines.append(
            (
                "CONTEXT vs RESIDUAL "
                f"ΔLL="
                f"{delta['logloss_vs_residual']:+.5f} "
                f"ΔBR="
                f"{delta['brier_vs_residual']:+.5f} "
                f"LL_FOLDS="
                f"{delta['improved_folds_logloss']}/5 "
                f"SIGNAL="
                + (
                    "PASS"
                    if delta[
                        "candidate_signal"
                    ]
                    else "FAIL"
                )
            )
        )

    lines.extend(
        [
            "",
            "DECISION RULE",
            (
                "Context signal PASS per market only if:"
            ),
            (
                "1) logloss < BASE_RESIDUAL"
            ),
            (
                "2) Brier   < BASE_RESIDUAL"
            ),
            (
                "3) logloss improves in >=3/5 folds"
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
