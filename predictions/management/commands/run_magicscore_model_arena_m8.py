"""M8 Specialist Stacker.

Learns how to combine M2b/M3b/M4/M5/M6 probabilities on the
FP4A-eligible Development segment.

Meta train:
    2025-01-01 <= kickoff < 2025-09-01

Meta validation:
    2025-09-01 <= kickoff < 2026-01-01

No random split.
No hyperparameter search.
No Archive 2026.
"""

import gzip
import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import joblib
import numpy as np

from sklearn.linear_model import LogisticRegression

from django.core.management.base import (
    BaseCommand,
    CommandError,
)

from predictions.services.model_arena.metrics import (
    summarize_predictions,
    validate_probability_vector,
)


MODEL_KEY = "m8_specialist_stacker"
MODEL_NAME = "M8 Specialist Probability Stacker"

META_CUTOFF = datetime(
    2025,
    9,
    1,
    tzinfo=timezone.utc,
)

MODEL_NAMES = (
    "M2b",
    "M3b",
    "M4",
    "M5",
    "M6",
)


def sha256(path):
    digest = hashlib.sha256()

    with Path(path).open("rb") as stream:
        for chunk in iter(
            lambda: stream.read(1024 * 1024),
            b"",
        ):
            digest.update(chunk)

    return digest.hexdigest()


def atomic_json(path, payload):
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


def load_rows(path):
    rows = []

    with gzip.open(
        path,
        "rt",
        encoding="utf-8",
    ) as stream:
        for line in stream:
            if line.strip():
                rows.append(
                    json.loads(line)
                )

    return rows


def feature_matrix(rows):
    """
    15 raw probabilities only.

    Deliberately simple first stacker:
    no odds
    no market
    no hand-built disagreement features
    no tuning
    """
    return np.asarray(
        [
            [
                probability
                for model in MODEL_NAMES
                for probability in row[model]
            ]
            for row in rows
        ],
        dtype=float,
    )


def probabilities(rows, name):
    return np.asarray(
        [
            row[name]
            for row in rows
        ],
        dtype=float,
    )


def labels(rows):
    return np.asarray(
        [
            int(row["actual"])
            for row in rows
        ],
        dtype=int,
    )


def average(*matrices):
    return np.mean(
        np.stack(
            matrices,
            axis=0,
        ),
        axis=0,
    )


def metrics(y, p):
    prediction_rows = [
        {
            "outcome": int(actual),
            "probabilities": (
                validate_probability_vector(
                    probability
                )
            ),
        }
        for actual, probability
        in zip(y, p)
    ]

    result = summarize_predictions(
        prediction_rows
    )

    pred = np.argmax(
        p,
        axis=1,
    )

    confidence = np.max(
        p,
        axis=1,
    )

    result["accuracy"] = float(
        np.mean(
            pred == y
        )
    )

    result["mean_confidence"] = float(
        np.mean(
            confidence
        )
    )

    result["calibration_gap"] = float(
        result["accuracy"]
        - result["mean_confidence"]
    )

    result["high_confidence"] = {}

    for threshold in (
        0.55,
        0.60,
        0.65,
        0.70,
        0.75,
        0.80,
        0.85,
        0.90,
    ):
        mask = (
            confidence
            >= threshold
        )

        n = int(
            np.sum(mask)
        )

        result[
            "high_confidence"
        ][
            f"{threshold:.2f}"
        ] = {
            "n": n,

            "coverage": (
                n / len(y)
            ),

            "accuracy": (
                float(
                    np.mean(
                        pred[mask]
                        == y[mask]
                    )
                )
                if n
                else None
            ),

            "mean_confidence": (
                float(
                    np.mean(
                        confidence[mask]
                    )
                )
                if n
                else None
            ),
        }

    return result


class Command(BaseCommand):
    help = (
        "Run time-split M8 Specialist Stacker."
    )

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--root",
            default=(
                "artifacts/model_arena/fp4a_v2"
            ),
        )

    def handle(
        self,
        *args,
        **options,
    ):
        root = (
            Path(
                options["root"]
            )
            .expanduser()
            .resolve()
        )

        source = (
            root
            / (
                "specialist_arena_"
                "development_predictions.jsonl.gz"
            )
        )

        if not source.exists():
            raise CommandError(
                f"Missing Specialist Arena predictions: {source}"
            )

        model_dir = (
            root
            / "models"
            / MODEL_KEY
        )

        model_path = (
            model_dir
            / "model.joblib"
        )

        manifest_path = (
            model_dir
            / "manifest.json"
        )

        report_path = (
            root
            / "m8_stacker_time_validation.json"
        )

        text_path = (
            root
            / "m8_stacker_time_validation.txt"
        )

        predictions_path = (
            root
            / (
                "m8_stacker_time_validation_"
                "predictions.jsonl.gz"
            )
        )

        for path in (
            report_path,
            text_path,
            predictions_path,
        ):
            if path.exists():
                raise CommandError(
                    "Refusing to overwrite: "
                    + str(path)
                )

        self.stdout.write(
            "Loading Specialist Arena..."
        )

        rows = load_rows(
            source
        )

        train_rows = []
        validation_rows = []

        for row in rows:
            kickoff = datetime.fromisoformat(
                row["kickoff"]
            )

            if kickoff < META_CUTOFF:
                train_rows.append(
                    row
                )
            else:
                validation_rows.append(
                    row
                )

        self.stdout.write(
            f"Meta TRAIN:      "
            f"{len(train_rows)}"
        )

        self.stdout.write(
            f"Meta VALIDATION: "
            f"{len(validation_rows)}"
        )

        if len(train_rows) < 10000:
            raise CommandError(
                "Meta training sample unexpectedly small"
            )

        if len(validation_rows) < 3000:
            raise CommandError(
                "Meta validation sample unexpectedly small"
            )

        train_x = feature_matrix(
            train_rows
        )

        train_y = labels(
            train_rows
        )

        validation_x = feature_matrix(
            validation_rows
        )

        validation_y = labels(
            validation_rows
        )

        self.stdout.write(
            "Fitting fixed LogisticRegression stacker..."
        )

        model = LogisticRegression(
            C=1.0,
            solver="lbfgs",
            max_iter=2000,
        )

        model.fit(
            train_x,
            train_y,
        )

        if list(
            model.classes_
        ) != [0, 1, 2]:
            raise CommandError(
                "Unexpected M8 class order"
            )

        p8 = np.asarray(
            model.predict_proba(
                validation_x
            ),
            dtype=float,
        )

        p2 = probabilities(
            validation_rows,
            "M2b",
        )

        p3 = probabilities(
            validation_rows,
            "M3b",
        )

        p4 = probabilities(
            validation_rows,
            "M4",
        )

        p5 = probabilities(
            validation_rows,
            "M5",
        )

        p6 = probabilities(
            validation_rows,
            "M6",
        )

        fp3_avg = average(
            p2,
            p3,
            p4,
        )

        rich_avg = average(
            p5,
            p6,
        )

        all5_avg = average(
            p2,
            p3,
            p4,
            p5,
            p6,
        )

        matrices = {
            "M6": p6,
            "FP3_AVG": fp3_avg,
            "RICH_AVG": rich_avg,
            "ALL5_AVG": all5_avg,
            "M8": p8,
        }

        results = {
            name: metrics(
                validation_y,
                matrix,
            )
            for name, matrix
            in matrices.items()
        }

        # --------------------------------------------------
        # Save immutable M8 artifact.
        # --------------------------------------------------

        model_dir.mkdir(
            parents=True,
            exist_ok=True,
        )

        if model_path.exists():
            raise CommandError(
                f"M8 model already exists: {model_path}"
            )

        temporary = (
            model_dir
            / ".model.joblib.tmp"
        )

        joblib.dump(
            model,
            temporary,
        )

        os.replace(
            temporary,
            model_path,
        )

        feature_names = [
            f"{model_name}_{outcome}"
            for model_name in MODEL_NAMES
            for outcome in (
                "H",
                "D",
                "A",
            )
        ]

        manifest = {
            "model_key": MODEL_KEY,
            "model_name": MODEL_NAME,

            "feature_names": (
                feature_names
            ),

            "model_type": (
                "LogisticRegression"
            ),

            "C": 1.0,

            "solver": "lbfgs",

            "meta_train_end_exclusive": (
                META_CUTOFF.isoformat()
            ),

            "meta_train_n": (
                len(train_rows)
            ),

            "meta_validation_n": (
                len(validation_rows)
            ),

            "random_split": False,

            "hyperparameter_search": False,

            "uses_bookmaker_data": False,

            "archive_2026_evaluated": False,

            "source_sha256": (
                sha256(
                    source
                )
            ),

            "model_sha256": (
                sha256(
                    model_path
                )
            ),
        }

        atomic_json(
            manifest_path,
            manifest,
        )

        report = {
            "cutoff": (
                META_CUTOFF.isoformat()
            ),

            "train_n": (
                len(train_rows)
            ),

            "validation_n": (
                len(validation_rows)
            ),

            "models": (
                results
            ),

            "policy": {
                "time_split": True,
                "random_split": False,
                "hyperparameter_search": False,
                "archive_2026_evaluated": False,
                "bookmaker_data_used": False,
            },
        }

        atomic_json(
            report_path,
            report,
        )

        with gzip.open(
            predictions_path,
            "wt",
            encoding="utf-8",
        ) as stream:

            for (
                row,
                probability,
            ) in zip(
                validation_rows,
                p8,
            ):
                stream.write(
                    json.dumps(
                        {
                            "match_id": (
                                row["match_id"]
                            ),

                            "kickoff": (
                                row["kickoff"]
                            ),

                            "actual": (
                                row["actual"]
                            ),

                            "M8": [
                                float(x)
                                for x in probability
                            ],
                        },
                        sort_keys=True,
                    )
                    + "\n"
                )

        # --------------------------------------------------
        # Text report.
        # --------------------------------------------------

        lines = [
            "=" * 118,
            (
                "MAGICSCORE MODEL ARENA — "
                "M8 SPECIALIST STACKER"
            ),
            "=" * 118,
            "",
            (
                "META TRAIN: "
                f"{len(train_rows)}"
            ),
            (
                "META VALIDATION: "
                f"{len(validation_rows)}"
            ),
            (
                "Cutoff: "
                f"{META_CUTOFF.isoformat()}"
            ),
            "",
            (
                "TIME SPLIT / "
                "NO RANDOM SPLIT / "
                "NO HYPERPARAMETER SEARCH"
            ),
            "",
            "VALIDATION SCORECARD",
            "-" * 118,
        ]

        for name in (
            "M6",
            "FP3_AVG",
            "RICH_AVG",
            "ALL5_AVG",
            "M8",
        ):
            r = results[
                name
            ]

            lines.append(
                f"{name:10s} "
                f"ACC="
                f"{r['accuracy']*100:6.2f}% "
                f"LL="
                f"{r['multiclass_logloss']:.6f} "
                f"BR="
                f"{r['multiclass_brier']:.6f} "
                f"DRAW_AUC="
                f"{r['draw']['roc_auc']:.6f} "
                f"HA_AUC="
                f"{r['home_away']['roc_auc']:.6f} "
                f"CONF="
                f"{r['mean_confidence']*100:6.2f}% "
                f"CAL="
                f"{r['calibration_gap']*100:+6.2f}pp"
            )

        lines.extend(
            [
                "",
                "M8 DELTA VS BASELINES",
                "-" * 118,
            ]
        )

        m8 = results[
            "M8"
        ]

        for name in (
            "M6",
            "RICH_AVG",
            "ALL5_AVG",
        ):
            r = results[
                name
            ]

            lines.append(
                f"vs {name:9s} "
                f"ACC="
                f"{(m8['accuracy'] - r['accuracy'])*100:+.3f}pp "
                f"LL="
                f"{m8['multiclass_logloss'] - r['multiclass_logloss']:+.6f} "
                f"BR="
                f"{m8['multiclass_brier'] - r['multiclass_brier']:+.6f} "
                f"DRAW_AUC="
                f"{m8['draw']['roc_auc'] - r['draw']['roc_auc']:+.6f} "
                f"HA_AUC="
                f"{m8['home_away']['roc_auc'] - r['home_away']['roc_auc']:+.6f}"
            )

        lines.extend(
            [
                "",
                "HIGH-CONFIDENCE VALIDATION",
                "-" * 118,
                (
                    f"{'MODEL':10s}"
                    f"{'THR':>7s}"
                    f"{'N':>8s}"
                    f"{'COV':>9s}"
                    f"{'ACC':>10s}"
                    f"{'CONF':>10s}"
                ),
            ]
        )

        for name in (
            "M6",
            "RICH_AVG",
            "ALL5_AVG",
            "M8",
        ):
            for threshold in (
                "0.60",
                "0.65",
                "0.70",
                "0.75",
                "0.80",
                "0.85",
                "0.90",
            ):
                row = (
                    results[
                        name
                    ][
                        "high_confidence"
                    ][
                        threshold
                    ]
                )

                acc = (
                    f"{row['accuracy']*100:8.2f}%"
                    if row[
                        "accuracy"
                    ] is not None
                    else "     n/a"
                )

                conf = (
                    f"{row['mean_confidence']*100:8.2f}%"
                    if row[
                        "mean_confidence"
                    ] is not None
                    else "     n/a"
                )

                lines.append(
                    f"{name:10s}"
                    f"{threshold:>7s}"
                    f"{row['n']:8d}"
                    f"{row['coverage']*100:8.2f}%"
                    f"{acc:>10s}"
                    f"{conf:>10s}"
                )

            lines.append("")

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
            f"Model:  {model_path}"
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
