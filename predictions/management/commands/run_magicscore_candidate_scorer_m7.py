"""M7 Candidate Outcome Scorer v1.

Binary question:
    Given a concrete 1X2 outcome offered at odds 1.40-3.00,
    what is the probability that THIS outcome will hit?

M7U:
    universal scorer using market + FP3 models.

M7R:
    rich scorer using market + FP3 + FP4A specialists.

Retrospective time split:
    TRAIN       kickoff < 2026-09-15 UTC
    VALIDATION  kickoff >= 2026-09-15 UTC

Important:
    This is retrospective model development, NOT prospective validation.
    No random split.
    No hyperparameter search.
    No threshold optimization.
"""

import gzip
import hashlib
import json
import os
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import joblib
import numpy as np

from django.core.management.base import (
    BaseCommand,
    CommandError,
)

from sklearn.linear_model import (
    LogisticRegression,
)

from sklearn.metrics import (
    brier_score_loss,
    log_loss,
    roc_auc_score,
)

from sklearn.pipeline import (
    Pipeline,
)

from sklearn.preprocessing import (
    StandardScaler,
)


CUTOFF = datetime(
    2026,
    9,
    15,
    tzinfo=timezone.utc,
)

MODEL_VERSION = (
    "candidate_scorer_m7_v1"
)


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


def atomic_json(
    path,
    payload,
):
    temporary = path.with_name(
        f".{path.name}.tmp"
    )

    temporary.write_text(
        json.dumps(
            payload,
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )

    os.replace(
        temporary,
        path,
    )


def load_close_rows(
    path,
):
    rows = []

    seen = set()

    with gzip.open(
        path,
        "rt",
        encoding="utf-8",
    ) as stream:

        for line in stream:
            if not line.strip():
                continue

            row = json.loads(
                line
            )

            if row[
                "mode"
            ] != "CLOSE":
                continue

            key = (
                int(
                    row[
                        "match_id"
                    ]
                ),
                int(
                    row[
                        "outcome"
                    ]
                ),
            )

            if key in seen:
                raise CommandError(
                    f"Duplicate CLOSE candidate: {key}"
                )

            seen.add(
                key
            )

            rows.append(
                row
            )

    rows.sort(
        key=lambda row: (
            row["kickoff"],
            row["match_id"],
            row["outcome"],
        )
    )

    return rows


def universal_vector(
    row,
):
    outcome = int(
        row[
            "outcome"
        ]
    )

    p2 = float(
        row[
            "m2b_probability"
        ]
    )

    p3 = float(
        row[
            "m3b_probability"
        ]
    )

    p4 = float(
        row[
            "m4_probability"
        ]
    )

    fp3 = float(
        row[
            "fp3_avg_probability"
        ]
    )

    market = float(
        row[
            "market_probability"
        ]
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
            float(
                row[
                    "odds"
                ]
            ),

            market,

            float(
                row[
                    "market_rank"
                ]
            ),

            float(
                bool(
                    row[
                        "is_market_favorite"
                    ]
                )
            ),

            float(
                outcome == 0
            ),

            float(
                outcome == 1
            ),

            float(
                outcome == 2
            ),

            p2,
            p3,
            p4,

            fp3,

            float(
                np.std(
                    values
                )
            ),

            float(
                np.max(
                    values
                )
                - np.min(
                    values
                )
            ),

            fp3 - market,

            p2 - market,
            p3 - market,
            p4 - market,

            abs(
                p2 - p3
            ),

            abs(
                p2 - p4
            ),

            abs(
                p3 - p4
            ),
        ],
        dtype=float,
    )


def rich_vector(
    row,
):
    base = universal_vector(
        row
    )

    p2 = float(
        row[
            "m2b_probability"
        ]
    )

    p3 = float(
        row[
            "m3b_probability"
        ]
    )

    p4 = float(
        row[
            "m4_probability"
        ]
    )

    p5 = float(
        row[
            "m5_probability"
        ]
    )

    p6 = float(
        row[
            "m6_probability"
        ]
    )

    fp3 = float(
        row[
            "fp3_avg_probability"
        ]
    )

    rich = float(
        row[
            "rich_avg_probability"
        ]
    )

    all5 = float(
        row[
            "all5_avg_probability"
        ]
    )

    market = float(
        row[
            "market_probability"
        ]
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

            abs(
                p5 - p6
            ),

            rich - fp3,

            float(
                np.std(
                    five
                )
            ),

            float(
                np.max(
                    five
                )
                - np.min(
                    five
                )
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


def binary_metrics(
    y,
    probabilities,
):
    p = np.asarray(
        probabilities,
        dtype=float,
    )

    y = np.asarray(
        y,
        dtype=int,
    )

    p = np.clip(
        p,
        1e-9,
        1.0 - 1e-9,
    )

    return {
        "n": int(
            len(y)
        ),

        "positive_rate": float(
            np.mean(
                y
            )
        ),

        "mean_probability": float(
            np.mean(
                p
            )
        ),

        "calibration_gap": float(
            np.mean(y)
            - np.mean(p)
        ),

        "logloss": float(
            log_loss(
                y,
                p,
                labels=[
                    0,
                    1,
                ],
            )
        ),

        "brier": float(
            brier_score_loss(
                y,
                p,
            )
        ),

        "roc_auc": (
            float(
                roc_auc_score(
                    y,
                    p,
                )
            )
            if len(
                np.unique(
                    y
                )
            ) == 2
            else None
        ),
    }


def selection_summary(
    rows,
    probabilities,
    ev_min,
):
    """
    Product-like selection:
    choose at most ONE candidate per match — highest predicted EV.
    Then apply a fixed minimum predicted EV threshold.
    """

    groups = defaultdict(
        list
    )

    for index, row in enumerate(
        rows
    ):
        probability = float(
            probabilities[
                index
            ]
        )

        odds = float(
            row[
                "odds"
            ]
        )

        predicted_ev = (
            probability
            * odds
            - 1.0
        )

        groups[
            int(
                row[
                    "match_id"
                ]
            )
        ].append(
            (
                predicted_ev,
                probability,
                index,
            )
        )

    chosen = []

    for match_id, values in (
        groups.items()
    ):
        best = max(
            values,
            key=lambda item: (
                item[0],
                item[1],
            ),
        )

        predicted_ev, probability, index = (
            best
        )

        if predicted_ev < ev_min:
            continue

        row = rows[
            index
        ]

        chosen.append(
            (
                row,
                probability,
                predicted_ev,
            )
        )

    n = len(
        chosen
    )

    if not n:
        return {
            "n": 0,
            "matches": 0,
            "hit_rate": None,
            "avg_odds": None,
            "profit_units": 0.0,
            "roi": None,
            "mean_predicted_probability": None,
            "mean_predicted_ev": None,
        }

    hits = sum(
        bool(
            row[
                "hit"
            ]
        )
        for row, _, _
        in chosen
    )

    profit = sum(
        float(
            row[
                "profit_units"
            ]
        )
        for row, _, _
        in chosen
    )

    return {
        "n": n,

        "matches": n,

        "hit_rate": (
            hits / n
        ),

        "avg_odds": (
            sum(
                float(
                    row[
                        "odds"
                    ]
                )
                for row, _, _
                in chosen
            )
            / n
        ),

        "profit_units": (
            profit
        ),

        "roi": (
            profit / n
        ),

        "mean_predicted_probability": (
            sum(
                probability
                for _, probability, _
                in chosen
            )
            / n
        ),

        "mean_predicted_ev": (
            sum(
                predicted_ev
                for _, _, predicted_ev
                in chosen
            )
            / n
        ),
    }


def split_rows(
    rows,
):
    train = []
    validation = []

    for row in rows:
        kickoff = (
            datetime.fromisoformat(
                row[
                    "kickoff"
                ]
            )
        )

        if kickoff < CUTOFF:
            train.append(
                row
            )

        else:
            validation.append(
                row
            )

    return (
        train,
        validation,
    )


def fit_binary_model(
    train_x,
    train_y,
):
    model = Pipeline(
        [
            (
                "scale",
                StandardScaler(),
            ),

            (
                "logistic",
                LogisticRegression(
                    C=1.0,
                    solver="lbfgs",
                    max_iter=3000,
                    random_state=42,
                ),
            ),
        ]
    )

    model.fit(
        train_x,
        train_y,
    )

    return model


def predict_binary(
    model,
    x,
):
    classes = list(
        model.named_steps[
            "logistic"
        ].classes_
    )

    if classes != [
        0,
        1,
    ]:
        raise CommandError(
            f"Unexpected binary classes: {classes}"
        )

    return np.asarray(
        model.predict_proba(
            x
        )[
            :,
            1
        ],
        dtype=float,
    )


class Command(BaseCommand):
    help = (
        "Run M7U/M7R Candidate Outcome "
        "binary probability scorers."
    )

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--source",
            default=(
                "artifacts/model_arena/"
                "candidate_outcome_v2_backtest/"
                "candidate_outcome_v2_backtest.jsonl.gz"
            ),
        )

        parser.add_argument(
            "--output-root",
            default=(
                "artifacts/model_arena/"
                "candidate_scorer_m7_v1"
            ),
        )

    def handle(
        self,
        *args,
        **options,
    ):
        source = (
            Path(
                options[
                    "source"
                ]
            )
            .expanduser()
            .resolve()
        )

        root = (
            Path(
                options[
                    "output_root"
                ]
            )
            .expanduser()
            .resolve()
        )

        if not source.exists():
            raise CommandError(
                f"Backtest source missing: {source}"
            )

        root.mkdir(
            parents=True,
            exist_ok=True,
        )

        report_path = (
            root
            / "m7_time_validation.json"
        )

        text_path = (
            root
            / "m7_time_validation.txt"
        )

        predictions_path = (
            root
            / "m7_time_validation_predictions.jsonl.gz"
        )

        m7u_path = (
            root
            / "m7u_model.joblib"
        )

        m7r_path = (
            root
            / "m7r_model.joblib"
        )

        manifest_path = (
            root
            / "manifest.json"
        )

        for path in (
            report_path,
            text_path,
            predictions_path,
            m7u_path,
            m7r_path,
            manifest_path,
        ):
            if path.exists():
                raise CommandError(
                    "Refusing to overwrite: "
                    + str(path)
                )

        self.stdout.write(
            "Loading CLOSE Candidate Outcome rows..."
        )

        rows = load_close_rows(
            source
        )

        train_u, valid_u = (
            split_rows(
                rows
            )
        )

        rich_rows = [
            row
            for row in rows
            if (
                row[
                    "rich_available"
                ]
            )
        ]

        train_r, valid_r = (
            split_rows(
                rich_rows
            )
        )

        self.stdout.write(
            f"Universal TRAIN:      "
            f"{len(train_u)} rows / "
            f"{len(set(row['match_id'] for row in train_u))} matches"
        )

        self.stdout.write(
            f"Universal VALIDATION: "
            f"{len(valid_u)} rows / "
            f"{len(set(row['match_id'] for row in valid_u))} matches"
        )

        self.stdout.write(
            f"Rich TRAIN:           "
            f"{len(train_r)} rows / "
            f"{len(set(row['match_id'] for row in train_r))} matches"
        )

        self.stdout.write(
            f"Rich VALIDATION:      "
            f"{len(valid_r)} rows / "
            f"{len(set(row['match_id'] for row in valid_r))} matches"
        )

        if len(
            train_u
        ) < 2000:
            raise CommandError(
                "Universal training set too small"
            )

        if len(
            valid_u
        ) < 1000:
            raise CommandError(
                "Universal validation set too small"
            )

        if len(
            train_r
        ) < 500:
            raise CommandError(
                "Rich training set too small"
            )

        if len(
            valid_r
        ) < 300:
            raise CommandError(
                "Rich validation set too small"
            )

        # --------------------------------------------------
        # M7U
        # --------------------------------------------------

        train_u_x = np.asarray(
            [
                universal_vector(
                    row
                )
                for row in train_u
            ],
            dtype=float,
        )

        train_u_y = np.asarray(
            [
                int(
                    row[
                        "hit"
                    ]
                )
                for row in train_u
            ],
            dtype=int,
        )

        valid_u_x = np.asarray(
            [
                universal_vector(
                    row
                )
                for row in valid_u
            ],
            dtype=float,
        )

        valid_u_y = np.asarray(
            [
                int(
                    row[
                        "hit"
                    ]
                )
                for row in valid_u
            ],
            dtype=int,
        )

        self.stdout.write(
            "Fitting M7U Universal Candidate Scorer..."
        )

        m7u = fit_binary_model(
            train_u_x,
            train_u_y,
        )

        p7u = predict_binary(
            m7u,
            valid_u_x,
        )

        market_u = np.asarray(
            [
                float(
                    row[
                        "market_probability"
                    ]
                )
                for row in valid_u
            ],
            dtype=float,
        )

        fp3_u = np.asarray(
            [
                float(
                    row[
                        "fp3_avg_probability"
                    ]
                )
                for row in valid_u
            ],
            dtype=float,
        )

        # --------------------------------------------------
        # M7R
        # --------------------------------------------------

        train_r_x = np.asarray(
            [
                rich_vector(
                    row
                )
                for row in train_r
            ],
            dtype=float,
        )

        train_r_y = np.asarray(
            [
                int(
                    row[
                        "hit"
                    ]
                )
                for row in train_r
            ],
            dtype=int,
        )

        valid_r_x = np.asarray(
            [
                rich_vector(
                    row
                )
                for row in valid_r
            ],
            dtype=float,
        )

        valid_r_y = np.asarray(
            [
                int(
                    row[
                        "hit"
                    ]
                )
                for row in valid_r
            ],
            dtype=int,
        )

        self.stdout.write(
            "Fitting M7R Rich Candidate Scorer..."
        )

        m7r = fit_binary_model(
            train_r_x,
            train_r_y,
        )

        p7r = predict_binary(
            m7r,
            valid_r_x,
        )

        market_r = np.asarray(
            [
                float(
                    row[
                        "market_probability"
                    ]
                )
                for row in valid_r
            ],
            dtype=float,
        )

        fp3_r = np.asarray(
            [
                float(
                    row[
                        "fp3_avg_probability"
                    ]
                )
                for row in valid_r
            ],
            dtype=float,
        )

        rich_r = np.asarray(
            [
                float(
                    row[
                        "rich_avg_probability"
                    ]
                )
                for row in valid_r
            ],
            dtype=float,
        )

        all5_r = np.asarray(
            [
                float(
                    row[
                        "all5_avg_probability"
                    ]
                )
                for row in valid_r
            ],
            dtype=float,
        )

        # --------------------------------------------------
        # Metrics
        # --------------------------------------------------

        universal_metrics = {
            "MARKET": (
                binary_metrics(
                    valid_u_y,
                    market_u,
                )
            ),

            "FP3_AVG": (
                binary_metrics(
                    valid_u_y,
                    fp3_u,
                )
            ),

            "M7U": (
                binary_metrics(
                    valid_u_y,
                    p7u,
                )
            ),
        }

        rich_metrics = {
            "MARKET": (
                binary_metrics(
                    valid_r_y,
                    market_r,
                )
            ),

            "FP3_AVG": (
                binary_metrics(
                    valid_r_y,
                    fp3_r,
                )
            ),

            "RICH_AVG": (
                binary_metrics(
                    valid_r_y,
                    rich_r,
                )
            ),

            "ALL5_AVG": (
                binary_metrics(
                    valid_r_y,
                    all5_r,
                )
            ),

            "M7R": (
                binary_metrics(
                    valid_r_y,
                    p7r,
                )
            ),
        }

        ev_thresholds = (
            0.00,
            0.02,
            0.05,
            0.10,
        )

        selection_u = {
            f"{threshold:.2f}": (
                selection_summary(
                    valid_u,
                    p7u,
                    threshold,
                )
            )
            for threshold
            in ev_thresholds
        }

        selection_r = {
            f"{threshold:.2f}": (
                selection_summary(
                    valid_r,
                    p7r,
                    threshold,
                )
            )
            for threshold
            in ev_thresholds
        }

        # --------------------------------------------------
        # Store models.
        # --------------------------------------------------

        joblib.dump(
            m7u,
            m7u_path,
        )

        joblib.dump(
            m7r,
            m7r_path,
        )

        # Standardized coefficients are useful diagnostically.
        coef_u = (
            m7u.named_steps[
                "logistic"
            ].coef_[0]
        )

        coef_r = (
            m7r.named_steps[
                "logistic"
            ].coef_[0]
        )

        rich_feature_names = (
            UNIVERSAL_FEATURES
            + RICH_EXTRA_FEATURES
        )

        coefficients_u = sorted(
            [
                {
                    "feature": name,
                    "coefficient": float(
                        value
                    ),
                }
                for name, value
                in zip(
                    UNIVERSAL_FEATURES,
                    coef_u,
                )
            ],
            key=lambda item: abs(
                item[
                    "coefficient"
                ]
            ),
            reverse=True,
        )

        coefficients_r = sorted(
            [
                {
                    "feature": name,
                    "coefficient": float(
                        value
                    ),
                }
                for name, value
                in zip(
                    rich_feature_names,
                    coef_r,
                )
            ],
            key=lambda item: abs(
                item[
                    "coefficient"
                ]
            ),
            reverse=True,
        )

        report = {
            "model_version": (
                MODEL_VERSION
            ),

            "warning": (
                "Retrospective time-held validation. "
                "Not prospective evidence."
            ),

            "cutoff": (
                CUTOFF.isoformat()
            ),

            "universal": {
                "train_n": len(
                    train_u
                ),

                "validation_n": len(
                    valid_u
                ),

                "metrics": (
                    universal_metrics
                ),

                "selection_by_predicted_ev": (
                    selection_u
                ),

                "coefficients": (
                    coefficients_u
                ),
            },

            "rich": {
                "train_n": len(
                    train_r
                ),

                "validation_n": len(
                    valid_r
                ),

                "metrics": (
                    rich_metrics
                ),

                "selection_by_predicted_ev": (
                    selection_r
                ),

                "coefficients": (
                    coefficients_r
                ),
            },
        }

        atomic_json(
            report_path,
            report,
        )

        manifest = {
            "model_version": (
                MODEL_VERSION
            ),

            "source": str(
                source
            ),

            "source_sha256": (
                sha256(
                    source
                )
            ),

            "cutoff": (
                CUTOFF.isoformat()
            ),

            "random_split": False,

            "hyperparameter_search": False,

            "threshold_search": False,

            "uses_bookmaker_data": True,

            "universal_features": list(
                UNIVERSAL_FEATURES
            ),

            "rich_features": list(
                rich_feature_names
            ),

            "m7u_sha256": (
                sha256(
                    m7u_path
                )
            ),

            "m7r_sha256": (
                sha256(
                    m7r_path
                )
            ),
        }

        atomic_json(
            manifest_path,
            manifest,
        )

        # --------------------------------------------------
        # Validation prediction ledger.
        # --------------------------------------------------

        with gzip.open(
            predictions_path,
            "wt",
            encoding="utf-8",
        ) as stream:

            rich_prediction_map = {
                (
                    int(
                        row[
                            "match_id"
                        ]
                    ),
                    int(
                        row[
                            "outcome"
                        ]
                    ),
                ): float(
                    probability
                )
                for row, probability
                in zip(
                    valid_r,
                    p7r,
                )
            }

            for row, probability in zip(
                valid_u,
                p7u,
            ):
                key = (
                    int(
                        row[
                            "match_id"
                        ]
                    ),
                    int(
                        row[
                            "outcome"
                        ]
                    ),
                )

                stream.write(
                    json.dumps(
                        {
                            "match_id": (
                                row[
                                    "match_id"
                                ]
                            ),

                            "kickoff": (
                                row[
                                    "kickoff"
                                ]
                            ),

                            "outcome": (
                                row[
                                    "outcome"
                                ]
                            ),

                            "outcome_key": (
                                row[
                                    "outcome_key"
                                ]
                            ),

                            "odds": (
                                row[
                                    "odds"
                                ]
                            ),

                            "actual_hit": (
                                row[
                                    "hit"
                                ]
                            ),

                            "market_probability": (
                                row[
                                    "market_probability"
                                ]
                            ),

                            "m7u_probability": float(
                                probability
                            ),

                            "m7r_probability": (
                                rich_prediction_map.get(
                                    key
                                )
                            ),
                        },
                        sort_keys=True,
                    )
                    + "\n"
                )

        # --------------------------------------------------
        # Human-readable output.
        # --------------------------------------------------

        lines = [
            "=" * 122,
            (
                "MAGICSCORE M7 CANDIDATE "
                "OUTCOME SCORER v1"
            ),
            "=" * 122,
            "",
            (
                "RETROSPECTIVE TIME-HELD "
                "VALIDATION — NOT PROSPECTIVE"
            ),
            "",
            (
                "Cutoff: "
                f"{CUTOFF.isoformat()}"
            ),
            "",
            (
                f"M7U TRAIN: "
                f"{len(train_u)} candidates"
            ),
            (
                f"M7U VALIDATION: "
                f"{len(valid_u)} candidates"
            ),
            (
                f"M7R TRAIN: "
                f"{len(train_r)} candidates"
            ),
            (
                f"M7R VALIDATION: "
                f"{len(valid_r)} candidates"
            ),
            "",
            "UNIVERSAL CANDIDATE PROBABILITY",
            "-" * 122,
            (
                f"{'MODEL':12s}"
                f"{'N':>8s}"
                f"{'HIT':>10s}"
                f"{'MEAN_P':>10s}"
                f"{'CAL':>10s}"
                f"{'LL':>12s}"
                f"{'BRIER':>12s}"
                f"{'AUC':>10s}"
            ),
        ]

        def metric_line(
            name,
            value,
        ):
            return (
                f"{name:12s}"
                f"{value['n']:8d}"
                f"{value['positive_rate']*100:9.2f}%"
                f"{value['mean_probability']*100:9.2f}%"
                f"{value['calibration_gap']*100:+9.2f}pp"
                f"{value['logloss']:12.6f}"
                f"{value['brier']:12.6f}"
                f"{value['roc_auc']:10.6f}"
            )

        for name in (
            "MARKET",
            "FP3_AVG",
            "M7U",
        ):
            lines.append(
                metric_line(
                    name,
                    universal_metrics[
                        name
                    ],
                )
            )

        lines.extend(
            [
                "",
                "RICH CANDIDATE PROBABILITY",
                "-" * 122,
                (
                    f"{'MODEL':12s}"
                    f"{'N':>8s}"
                    f"{'HIT':>10s}"
                    f"{'MEAN_P':>10s}"
                    f"{'CAL':>10s}"
                    f"{'LL':>12s}"
                    f"{'BRIER':>12s}"
                    f"{'AUC':>10s}"
                ),
            ]
        )

        for name in (
            "MARKET",
            "FP3_AVG",
            "RICH_AVG",
            "ALL5_AVG",
            "M7R",
        ):
            lines.append(
                metric_line(
                    name,
                    rich_metrics[
                        name
                    ],
                )
            )

        def add_selection(
            title,
            data,
        ):
            lines.extend(
                [
                    "",
                    title,
                    "-" * 122,
                    (
                        f"{'MIN EV':>8s}"
                        f"{'N':>8s}"
                        f"{'HIT':>10s}"
                        f"{'ODDS':>10s}"
                        f"{'PRED_P':>10s}"
                        f"{'PRED_EV':>11s}"
                        f"{'PROFIT':>12s}"
                        f"{'ROI':>10s}"
                    ),
                ]
            )

            for threshold in (
                "0.00",
                "0.02",
                "0.05",
                "0.10",
            ):
                row = data[
                    threshold
                ]

                if not row[
                    "n"
                ]:
                    lines.append(
                        f"{threshold:>8s}"
                        f"{0:8d}"
                    )

                    continue

                lines.append(
                    f"{threshold:>8s}"
                    f"{row['n']:8d}"
                    f"{row['hit_rate']*100:9.2f}%"
                    f"{row['avg_odds']:10.3f}"
                    f"{row['mean_predicted_probability']*100:9.2f}%"
                    f"{row['mean_predicted_ev']*100:10.2f}%"
                    f"{row['profit_units']:+12.2f}"
                    f"{row['roi']*100:+9.2f}%"
                )

        add_selection(
            (
                "M7U TOP-1 PER MATCH "
                "BY PREDICTED EV"
            ),
            selection_u,
        )

        add_selection(
            (
                "M7R TOP-1 PER RICH MATCH "
                "BY PREDICTED EV"
            ),
            selection_r,
        )

        lines.extend(
            [
                "",
                "M7U — TOP STANDARDIZED COEFFICIENTS",
                "-" * 122,
            ]
        )

        for item in (
            coefficients_u[:12]
        ):
            lines.append(
                f"{item['feature']:36s} "
                f"{item['coefficient']:+.6f}"
            )

        lines.extend(
            [
                "",
                "M7R — TOP STANDARDIZED COEFFICIENTS",
                "-" * 122,
            ]
        )

        for item in (
            coefficients_r[:15]
        ):
            lines.append(
                f"{item['feature']:36s} "
                f"{item['coefficient']:+.6f}"
            )

        text = "\n".join(
            lines
        ) + "\n"

        text_path.write_text(
            text
        )

        self.stdout.write(
            text
        )

        self.stdout.write(
            f"M7U:   {m7u_path}"
        )

        self.stdout.write(
            f"M7R:   {m7r_path}"
        )

        self.stdout.write(
            f"Report: {text_path}"
        )

        self.stdout.write(
            f"JSON:   {report_path}"
        )

        self.stdout.write(
            f"Preds:  {predictions_path}"
        )
