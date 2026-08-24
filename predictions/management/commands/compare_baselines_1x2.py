import numpy as np
import pandas as pd

from django.core.management.base import BaseCommand

from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    accuracy_score,
    balanced_accuracy_score,
    log_loss,
)
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler


SCOPES = ("overall", "venue")
WINDOWS = ("l5", "l10", "l20")
ELO_FEATURES = [
    "elo_diff",
    "elo_expected_home",
]

def make_features(metrics, modes):
    result = []

    for scope in SCOPES:
        for window in WINDOWS:
            for metric in metrics:
                base = f"{scope}_{window}_{metric}"

                for mode in modes:
                    result.append(
                        f"{mode}_{base}"
                    )

    return result


DIFF_FEATURES = make_features(
    metrics=(
        "ppm",
        "goals_for",
        "goals_against",
        "xg",
    ),
    modes=("diff",),
)

FULL_FEATURES = make_features(
    metrics=(
        "ppm",
        "goals_for",
        "goals_against",
        "xg",
    ),
    modes=(
        "home",
        "away",
        "diff",
    ),
)

FULL_NO_XG_FEATURES = make_features(
    metrics=(
        "ppm",
        "goals_for",
        "goals_against",
    ),
    modes=(
        "home",
        "away",
        "diff",
    ),
)


MODELS = {
    "DIFF": {
        "features": DIFF_FEATURES,
        "class_weight": None,
    },

    "DIFF_BALANCED": {
        "features": DIFF_FEATURES,
        "class_weight": "balanced",
    },

    "FULL": {
        "features": FULL_FEATURES,
        "class_weight": None,
    },

    "FULL_NO_XG": {
        "features": FULL_NO_XG_FEATURES,
        "class_weight": None,
    },

    "ELO_ONLY": {
        "features": ELO_FEATURES,
        "class_weight": None,
    },

    "DIFF_ELO": {
        "features": (
            DIFF_FEATURES
            + ELO_FEATURES
        ),
        "class_weight": None,
    },

    "DIFF_ELO_BALANCED": {
        "features": (
            DIFF_FEATURES
            + ELO_FEATURES
        ),
        "class_weight": "balanced",
    },
}


FOLDS = (
    (0.40, 0.55),
    (0.55, 0.70),
    (0.70, 0.85),
    (0.85, 1.00),
)


class Command(BaseCommand):

    help = "Compare multiple 1X2 logistic baselines"

    def add_arguments(self, parser):
        parser.add_argument(
            "--dataset",
            required=True,
        )

    def handle(self, *args, **options):

        df = pd.read_csv(
            options["dataset"]
        )

        df["start_timestamp"] = pd.to_datetime(
            df["start_timestamp"],
            utc=True,
        )

        df = (
            df
            .sort_values("start_timestamp")
            .reset_index(drop=True)
        )

        df = df[
            df["target_result"].isin(
                ["H", "D", "A"]
            )
        ].copy()

        self.stdout.write("")
        self.stdout.write("=" * 90)
        self.stdout.write(
            "1X2 BASELINE COMPARISON"
        )
        self.stdout.write("=" * 90)

        summary = {}

        for model_name, config in MODELS.items():

            features = config["features"]

            missing = [
                column
                for column in features
                if column not in df.columns
            ]

            if missing:
                raise ValueError(
                    f"{model_name}: missing columns: "
                    + ", ".join(missing)
                )

            self.stdout.write("")
            self.stdout.write(
                f"{model_name} "
                f"({len(features)} features)"
            )
            self.stdout.write("-" * 90)

            fold_results = []

            for fold_number, (
                train_fraction,
                test_fraction,
            ) in enumerate(
                FOLDS,
                start=1,
            ):

                train_end = int(
                    len(df)
                    * train_fraction
                )

                test_end = int(
                    len(df)
                    * test_fraction
                )

                train = df.iloc[
                    :train_end
                ]

                test = df.iloc[
                    train_end:test_end
                ]

                X_train = train[
                    features
                ]

                X_test = test[
                    features
                ]

                y_train = train[
                    "target_result"
                ]

                y_test = test[
                    "target_result"
                ]

                pipeline = Pipeline([
                    (
                        "imputer",
                        SimpleImputer(
                            strategy="median",
                        ),
                    ),
                    (
                        "scaler",
                        StandardScaler(),
                    ),
                    (
                        "model",
                        LogisticRegression(
                            max_iter=5000,
                            C=0.5,
                            class_weight=(
                                config[
                                    "class_weight"
                                ]
                            ),
                        ),
                    ),
                ])

                pipeline.fit(
                    X_train,
                    y_train,
                )

                predictions = (
                    pipeline.predict(
                        X_test
                    )
                )

                probabilities = (
                    pipeline.predict_proba(
                        X_test
                    )
                )

                classes = (
                    pipeline
                    .named_steps["model"]
                    .classes_
                )

                accuracy = accuracy_score(
                    y_test,
                    predictions,
                )

                balanced = (
                    balanced_accuracy_score(
                        y_test,
                        predictions,
                    )
                )

                loss = log_loss(
                    y_test,
                    probabilities,
                    labels=classes,
                )

                fold_results.append({
                    "accuracy": accuracy,
                    "balanced": balanced,
                    "log_loss": loss,
                })

                self.stdout.write(
                    f"Fold {fold_number}: "
                    f"acc={accuracy:.4f}  "
                    f"balanced={balanced:.4f}  "
                    f"logloss={loss:.4f}"
                )

            summary[model_name] = {
                "accuracy": np.mean([
                    item["accuracy"]
                    for item in fold_results
                ]),
                "balanced": np.mean([
                    item["balanced"]
                    for item in fold_results
                ]),
                "log_loss": np.mean([
                    item["log_loss"]
                    for item in fold_results
                ]),
                "accuracy_std": np.std([
                    item["accuracy"]
                    for item in fold_results
                ]),
            }

        self.stdout.write("")
        self.stdout.write("=" * 90)
        self.stdout.write("SUMMARY")
        self.stdout.write("=" * 90)

        self.stdout.write(
            f"{'MODEL':20s} "
            f"{'ACC':>8s} "
            f"{'BAL ACC':>10s} "
            f"{'LOGLOSS':>10s} "
            f"{'ACC STD':>10s}"
        )

        self.stdout.write("-" * 90)

        for model_name, values in summary.items():

            self.stdout.write(
                f"{model_name:20s} "
                f"{values['accuracy']:8.4f} "
                f"{values['balanced']:10.4f} "
                f"{values['log_loss']:10.4f} "
                f"{values['accuracy_std']:10.4f}"
            )
