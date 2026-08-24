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


SCOPES = (
    "overall",
    "venue",
)

WINDOWS = (
    "l5",
    "l10",
    "l20",
)

METRICS = (
    "ppm",
    "goals_for",
    "goals_against",
    "xg",
)


FEATURES = [
    f"diff_{scope}_{window}_{metric}"
    for scope in SCOPES
    for window in WINDOWS
    for metric in METRICS
]


def multiclass_brier(
    y_true,
    probabilities,
    classes,
):
    class_to_index = {
        label: index
        for index, label in enumerate(classes)
    }

    y_onehot = np.zeros_like(
        probabilities
    )

    for row_index, label in enumerate(
        y_true
    ):
        y_onehot[
            row_index,
            class_to_index[label],
        ] = 1.0

    return np.mean(
        np.sum(
            (
                probabilities
                - y_onehot
            ) ** 2,
            axis=1,
        )
    )


class Command(BaseCommand):

    help = "Walk-forward evaluation of 1X2 baseline"

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--dataset",
            required=True,
        )

    def handle(
        self,
        *args,
        **options,
    ):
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

        # ---------------------------------------------
        # Walk-forward folds
        # train_end, test_end
        # ---------------------------------------------

        folds = (
            (0.40, 0.55),
            (0.55, 0.70),
            (0.70, 0.85),
            (0.85, 1.00),
        )

        results = []

        self.stdout.write("")
        self.stdout.write("=" * 78)
        self.stdout.write(
            "1X2 WALK-FORWARD VALIDATION"
        )
        self.stdout.write("=" * 78)

        for fold_number, (
            train_fraction,
            test_fraction,
        ) in enumerate(
            folds,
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
                FEATURES
            ]

            y_train = train[
                "target_result"
            ]

            X_test = test[
                FEATURES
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

            classes = list(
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

            brier = multiclass_brier(
                y_test,
                probabilities,
                classes,
            )

            # -----------------------------------------
            # Probability-frequency baseline
            # -----------------------------------------

            frequencies = (
                y_train
                .value_counts(
                    normalize=True
                )
            )

            baseline_probs = np.array([
                [
                    frequencies.get(
                        class_name,
                        0.0,
                    )
                    for class_name
                    in classes
                ]
                for _ in range(
                    len(test)
                )
            ])

            baseline_loss = log_loss(
                y_test,
                baseline_probs,
                labels=classes,
            )

            baseline_predictions = (
                np.full(
                    len(test),
                    y_train
                    .value_counts()
                    .idxmax(),
                )
            )

            baseline_accuracy = (
                accuracy_score(
                    y_test,
                    baseline_predictions,
                )
            )

            results.append({
                "accuracy": accuracy,
                "balanced": balanced,
                "log_loss": loss,
                "brier": brier,
                "baseline_accuracy":
                    baseline_accuracy,
                "baseline_log_loss":
                    baseline_loss,
            })

            self.stdout.write("")
            self.stdout.write(
                f"FOLD {fold_number}"
            )

            self.stdout.write("-" * 78)

            self.stdout.write(
                f"Train: {len(train):3d} | "
                f"{train['start_timestamp'].min().date()} "
                f"-> "
                f"{train['start_timestamp'].max().date()}"
            )

            self.stdout.write(
                f"Test:  {len(test):3d} | "
                f"{test['start_timestamp'].min().date()} "
                f"-> "
                f"{test['start_timestamp'].max().date()}"
            )

            self.stdout.write(
                f"Accuracy:           "
                f"{accuracy:.4f}"
            )

            self.stdout.write(
                f"Balanced accuracy:  "
                f"{balanced:.4f}"
            )

            self.stdout.write(
                f"Log loss:           "
                f"{loss:.4f}"
            )

            self.stdout.write(
                f"Brier:              "
                f"{brier:.4f}"
            )

            self.stdout.write(
                f"Baseline accuracy:  "
                f"{baseline_accuracy:.4f}"
            )

            self.stdout.write(
                f"Baseline log loss:  "
                f"{baseline_loss:.4f}"
            )

        # ---------------------------------------------
        # SUMMARY
        # ---------------------------------------------

        self.stdout.write("")
        self.stdout.write("=" * 78)
        self.stdout.write(
            "SUMMARY"
        )
        self.stdout.write("=" * 78)

        for metric in (
            "accuracy",
            "balanced",
            "log_loss",
            "brier",
            "baseline_accuracy",
            "baseline_log_loss",
        ):

            values = [
                row[metric]
                for row in results
            ]

            self.stdout.write(
                f"{metric:22s} "
                f"mean={np.mean(values):.4f} "
                f"std={np.std(values):.4f}"
            )
