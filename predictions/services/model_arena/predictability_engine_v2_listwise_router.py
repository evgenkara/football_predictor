from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
from scipy.optimize import minimize
from sklearn.impute import SimpleImputer
from sklearn.preprocessing import StandardScaler

from predictions.services.model_arena.predictability_engine_v2_baseline import (
    make_folds,
    write_jsonl_gz,
)

from predictions.services.model_arena.predictability_engine_v2_pairwise_router import (
    MARKETS,
    selector_by_fold,
    selector_metrics,
)

from predictions.services.model_arena.predictability_engine_v2_pairwise_router_v2 import (
    PAIR_TEMPORAL,
    PAIR_RICH_LOCAL,
    PAIR_RICH_CONTEXT,
    build_rows,
    verify_expansion,
)

from predictions.services.model_arena.predictability_engine_v2_baseline import (
    verify_freeze,
)


EXPERIMENT = (
    "predictability_engine_v2_"
    "listwise_router_v1"
)

ROOT = Path(
    "artifacts/model_lab/"
    "predictability_engine_v2/"
    "listwise_router_v1"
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


FEATURE_SETS = {
    "LIST_TEMPORAL":
        PAIR_TEMPORAL,

    "LIST_RICH_LOCAL":
        PAIR_RICH_LOCAL,

    "LIST_RICH_CONTEXT":
        PAIR_RICH_CONTEXT,
}


# ============================================================
# GROUPING
# ============================================================


def group_matches(
    rows,
):
    grouped = defaultdict(dict)

    for row in rows:
        grouped[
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

    return grouped


def complete_groups(
    rows,
):
    grouped = group_matches(
        rows
    )

    return {
        match_id:
            markets
        for match_id, markets
        in grouped.items()
        if set(
            markets
        ) == set(
            MARKETS
        )
    }


# ============================================================
# MATRIX
# ============================================================


def raw_value(
    row,
    feature,
):
    value = (
        row[
            "features"
        ].get(
            feature
        )
    )

    if value is None:
        return np.nan

    try:
        value = float(
            value
        )
    except (
        TypeError,
        ValueError,
    ):
        return np.nan

    if not np.isfinite(
        value
    ):
        return np.nan

    return value


def candidate_matrix(
    groups,
    feature_names,
):
    matrix = []

    for markets in (
        groups.values()
    ):
        for market in MARKETS:
            row = markets[
                market
            ]

            matrix.append(
                [
                    raw_value(
                        row,
                        feature,
                    )
                    for feature
                    in feature_names
                ]
            )

    return np.asarray(
        matrix,
        dtype=float,
    )


# ============================================================
# LISTWISE MODEL
# ============================================================


class ListwiseModel:
    """
    Shared candidate-scoring model:

        score(market) = beta @ features(market)
        P(choice) = softmax(scores)

    Training target:
      1 correct market  -> 1.0 on that market
      2 correct markets -> 0.5 / 0.5
      0 or 3 correct    -> excluded from ranking loss

    choice_probability is NOT P(hit).
    """

    def __init__(
        self,
        feature_names,
        l2=1.0,
    ):
        self.feature_names = tuple(
            feature_names
        )

        self.l2 = float(
            l2
        )

        self.imputer = (
            SimpleImputer(
                strategy="median",
                keep_empty_features=True,
            )
        )

        self.scaler = (
            StandardScaler()
        )

        self.beta = None

        self.training_info = {}


    def _fit_transform_groups(
        self,
        groups,
    ):
        raw = candidate_matrix(
            groups,
            self.feature_names,
        )

        imputed = (
            self.imputer
            .fit_transform(
                raw
            )
        )

        scaled = (
            self.scaler
            .fit_transform(
                imputed
            )
        )

        output = {}

        pos = 0

        for match_id, markets in (
            groups.items()
        ):
            output[
                match_id
            ] = scaled[
                pos:
                pos + 3
            ]

            pos += 3

        return output


    def _transform_group(
        self,
        markets,
    ):
        raw = np.asarray(
            [
                [
                    raw_value(
                        markets[
                            market
                        ],
                        feature,
                    )
                    for feature
                    in self.feature_names
                ]
                for market in MARKETS
            ],
            dtype=float,
        )

        imputed = (
            self.imputer
            .transform(
                raw
            )
        )

        return (
            self.scaler
            .transform(
                imputed
            )
        )


    def fit(
        self,
        groups,
    ):
        informative = {}

        geometry = Counter()

        for match_id, markets in (
            groups.items()
        ):
            hits = np.asarray(
                [
                    int(
                        markets[
                            market
                        ][
                            "hit"
                        ]
                    )
                    for market in MARKETS
                ],
                dtype=float,
            )

            correct = int(
                hits.sum()
            )

            geometry[
                correct
            ] += 1

            if correct not in (
                1,
                2,
            ):
                continue

            informative[
                match_id
            ] = markets

        if not informative:
            raise RuntimeError(
                "No informative listwise "
                "training matches"
            )

        transformed = (
            self._fit_transform_groups(
                informative
            )
        )

        targets = {}

        for match_id, markets in (
            informative.items()
        ):
            hits = np.asarray(
                [
                    int(
                        markets[
                            market
                        ][
                            "hit"
                        ]
                    )
                    for market in MARKETS
                ],
                dtype=float,
            )

            targets[
                match_id
            ] = (
                hits
                / hits.sum()
            )

        n_features = len(
            self.feature_names
        )


        def objective(
            beta,
        ):
            loss = 0.0

            grad = np.zeros(
                n_features,
                dtype=float,
            )

            for match_id, X in (
                transformed.items()
            ):
                y = targets[
                    match_id
                ]

                scores = (
                    X @ beta
                )

                scores = (
                    scores
                    - np.max(
                        scores
                    )
                )

                exp_score = np.exp(
                    scores
                )

                p = (
                    exp_score
                    / exp_score.sum()
                )

                loss -= float(
                    np.sum(
                        y
                        * np.log(
                            np.clip(
                                p,
                                1e-12,
                                1.0,
                            )
                        )
                    )
                )

                grad += (
                    X.T
                    @ (
                        p - y
                    )
                )

            loss += (
                0.5
                * self.l2
                * float(
                    beta @ beta
                )
            )

            grad += (
                self.l2
                * beta
            )

            return (
                loss,
                grad,
            )


        initial = np.zeros(
            n_features,
            dtype=float,
        )

        result = minimize(
            fun=lambda beta:
                objective(
                    beta
                )[0],

            x0=initial,

            jac=lambda beta:
                objective(
                    beta
                )[1],

            method="L-BFGS-B",

            options={
                "maxiter":
                    2000,

                "ftol":
                    1e-10,

                "gtol":
                    1e-8,
            },
        )

        if not result.success:
            raise RuntimeError(
                "Listwise optimizer failed: "
                f"{result.message}"
            )

        self.beta = (
            result.x
        )

        self.training_info = {
            "matches_total":
                len(groups),

            "matches_informative":
                len(
                    informative
                ),

            "geometry":
                {
                    str(key):
                        int(value)
                    for key, value
                    in sorted(
                        geometry.items()
                    )
                },

            "features":
                n_features,

            "l2":
                self.l2,

            "optimizer_iterations":
                int(
                    result.nit
                ),

            "objective":
                float(
                    result.fun
                ),
        }

        return self


    def predict(
        self,
        markets,
    ):
        X = self._transform_group(
            markets
        )

        scores = (
            X
            @ self.beta
        )

        scores = (
            scores
            - np.max(
                scores
            )
        )

        exp_score = np.exp(
            scores
        )

        probability = (
            exp_score
            / exp_score.sum()
        )

        return {
            market:
                float(
                    probability[
                        idx
                    ]
                )
            for idx, market
            in enumerate(
                MARKETS
            )
        }


# ============================================================
# LISTWISE VALIDATION METRICS
# ============================================================


def listwise_metrics(
    rows,
    field,
):
    groups = complete_groups(
        rows
    )

    loss = 0.0
    informative = 0

    by_correct_count = {
        1: {
            "n": 0,
            "loss": 0.0,
        },

        2: {
            "n": 0,
            "loss": 0.0,
        },
    }

    for markets in (
        groups.values()
    ):
        hits = np.asarray(
            [
                int(
                    markets[
                        market
                    ][
                        "hit"
                    ]
                )
                for market in MARKETS
            ],
            dtype=float,
        )

        correct = int(
            hits.sum()
        )

        if correct not in (
            1,
            2,
        ):
            continue

        y = (
            hits
            / hits.sum()
        )

        p = np.asarray(
            [
                float(
                    markets[
                        market
                    ][field]
                )
                for market in MARKETS
            ],
            dtype=float,
        )

        p = (
            p
            / p.sum()
        )

        item_loss = -float(
            np.sum(
                y
                * np.log(
                    np.clip(
                        p,
                        1e-12,
                        1.0,
                    )
                )
            )
        )

        loss += item_loss
        informative += 1

        by_correct_count[
            correct
        ][
            "n"
        ] += 1

        by_correct_count[
            correct
        ][
            "loss"
        ] += item_loss

    result = {
        "n":
            informative,

        "cross_entropy":
            (
                loss
                / informative
                if informative
                else None
            ),
    }

    for correct in (
        1,
        2,
    ):
        item = (
            by_correct_count[
                correct
            ]
        )

        result[
            f"correct_{correct}"
        ] = {
            "n":
                item[
                    "n"
                ],

            "cross_entropy":
                (
                    item[
                        "loss"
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


# ============================================================
# RUN
# ============================================================


def run():
    freeze = verify_freeze()
    expansion = verify_expansion()

    (
        rows,
        enriched,
        targets,
    ) = build_rows()

    folds = make_folds(
        rows,
        n_folds=5,
        initial_fraction=0.40,
    )

    output = {}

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

        train_groups = (
            complete_groups(
                train_rows
            )
        )

        valid_groups = (
            complete_groups(
                valid_rows
            )
        )

        # Base output rows.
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

        fold_info = {
            "fold":
                fold[
                    "fold"
                ],

            "train_matches":
                len(
                    train_groups
                ),

            "valid_matches":
                len(
                    valid_groups
                ),

            "variants":
                {},
        }

        for (
            variant,
            feature_names,
        ) in FEATURE_SETS.items():
            model = ListwiseModel(
                feature_names,
                l2=1.0,
            )

            model.fit(
                train_groups
            )

            fold_info[
                "variants"
            ][variant] = (
                model.training_info
            )

            field = (
                "choice_"
                + variant.lower()
            )

            for match_id, markets in (
                valid_groups.items()
            ):
                probabilities = (
                    model.predict(
                        markets
                    )
                )

                for market in MARKETS:
                    output[
                        (
                            match_id,
                            market,
                        )
                    ][field] = (
                        probabilities[
                            market
                        ]
                    )

        training_report.append(
            fold_info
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

    variants = {
        "RAW_SUPPORT":
            "raw_support",

        "LIST_TEMPORAL":
            "choice_list_temporal",

        "LIST_RICH_LOCAL":
            "choice_list_rich_local",

        "LIST_RICH_CONTEXT":
            "choice_list_rich_context",
    }

    report_variants = {}

    raw_wins = None

    for name, field in (
        variants.items()
    ):
        selector = selector_metrics(
            predictions,
            field,
        )

        item = {
            "selector":
                selector,

            "selector_by_fold":
                selector_by_fold(
                    predictions,
                    field,
                ),
        }

        if name != "RAW_SUPPORT":
            item[
                "listwise"
            ] = listwise_metrics(
                predictions,
                field,
            )

        report_variants[
            name
        ] = item

        if name == "RAW_SUPPORT":
            raw_wins = selector[
                "wins"
            ]

    for name in (
        "LIST_TEMPORAL",
        "LIST_RICH_LOCAL",
        "LIST_RICH_CONTEXT",
    ):
        report_variants[
            name
        ][
            "selector"
        ][
            "delta_wins_vs_raw"
        ] = (
            report_variants[
                name
            ][
                "selector"
            ][
                "wins"
            ]
            - raw_wins
        )

    report = {
        "schema_version":
            1,

        "experiment":
            EXPERIMENT,

        "status":
            "HISTORICAL_WALK_FORWARD_OOF",

        "population": {
            "enriched_matches":
                len(
                    enriched
                ),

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

            "oof_rows":
                len(
                    predictions
                ),
        },

        "input": {
            "candidate_freeze_at":
                freeze[
                    "frozen_at"
                ],

            "feature_expansion_sha256":
                expansion[
                    "output"
                ][
                    "sha256"
                ],
        },

        "training":
            training_report,

        "feature_sets": {
            key:
                list(
                    value
                )
            for key, value
            in FEATURE_SETS.items()
        },

        "variants":
            report_variants,

        "scientific_contract": {
            "objective":
                "LISTWISE_SOFTMAX_ROUTING",

            "zero_correct_training":
                False,

            "three_correct_training":
                False,

            "one_correct_target":
                "ONE_HOT",

            "two_correct_target":
                "HALF_HALF",

            "choice_probability_is_p_hit":
                False,

            "random_split":
                False,

            "threshold_tuning":
                False,

            "regularization_tuning":
                False,

            "l2_fixed":
                1.0,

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
            "— LISTWISE ROUTER v1"
        ),
        "=" * 108,
        "",
        (
            "DIRECT 3-MARKET SOFTMAX ROUTING"
        ),
        (
            "1-CORRECT = ONE-HOT / "
            "2-CORRECT = 0.5 + 0.5"
        ),
        (
            "0-CORRECT / 3-CORRECT "
            "EXCLUDED FROM TRAINING LOSS"
        ),
        (
            "EXPANDING WALK-FORWARD OOF / "
            "NO HYPERPARAMETER TUNING"
        ),
        "",
        (
            f"Enriched matches: "
            f"{len(enriched)}"
        ),
        (
            f"Settled matches:  "
            f"{len(targets)}"
        ),
        (
            "OOF matches:      "
            f"{report['population']['oof_matches']}"
        ),
        "",
        "FEATURE SET SIZE",
    ]

    for (
        name,
        feature_names,
    ) in FEATURE_SETS.items():
        lines.append(
            f"{name:<22} "
            f"{len(feature_names)}"
        )

    lines.extend(
        [
            "",
            "TRAINING GEOMETRY",
        ]
    )

    for fold in training_report:
        first = (
            fold[
                "variants"
            ][
                "LIST_TEMPORAL"
            ]
        )

        geometry = first[
            "geometry"
        ]

        lines.append(
            (
                f"F{fold['fold']} "
                f"train={fold['train_matches']} "
                f"informative="
                f"{first['matches_informative']} "
                f"one={geometry.get('1',0)} "
                f"two={geometry.get('2',0)} "
                f"zero={geometry.get('0',0)} "
                f"three={geometry.get('3',0)}"
            )
        )

    for name in (
        "RAW_SUPPORT",
        "LIST_TEMPORAL",
        "LIST_RICH_LOCAL",
        "LIST_RICH_CONTEXT",
    ):
        section = (
            report_variants[
                name
            ]
        )

        selector = (
            section[
                "selector"
            ]
        )

        geometry = (
            selector[
                "geometry"
            ]
        )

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
                    + (
                        f"DELTA_W="
                        f"{selector['delta_wins_vs_raw']:+d} "
                        if name
                        != "RAW_SUPPORT"
                        else ""
                    )
                    + "MARKETS="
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

        if name != "RAW_SUPPORT":
            lm = (
                section[
                    "listwise"
                ]
            )

            lines.append(
                (
                    "LISTWISE "
                    f"N={lm['n']} "
                    f"CE={lm['cross_entropy']:.5f} "
                    f"CE1="
                    f"{lm['correct_1']['cross_entropy']:.5f} "
                    f"CE2="
                    f"{lm['correct_2']['cross_entropy']:.5f}"
                )
            )

    lines.extend(
        [
            "",
            "DECISION GATE",
            (
                "PASS candidate only if "
                "W >= 355/560 and improvement "
                "appears in >= 3/5 folds."
            ),
            (
                "Otherwise stop meta-router "
                "architecture search and move to "
                "Match Context Foundation v1."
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
