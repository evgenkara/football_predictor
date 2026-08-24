from pathlib import Path

import joblib
import numpy as np
import pandas as pd

from django.core.management.base import BaseCommand

from sklearn.compose import ColumnTransformer
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    accuracy_score,
    balanced_accuracy_score,
    classification_report,
    confusion_matrix,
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


class Command(BaseCommand):
    help = "Train first leakage-safe 1X2 baseline"

    def add_arguments(self, parser):
        parser.add_argument(
            "--dataset",
            required=True,
        )

        parser.add_argument(
            "--test-size",
            type=float,
            default=0.25,
        )

        parser.add_argument(
            "--output",
            default="models/baseline_1x2.joblib",
        )

    def handle(self, *args, **options):

        dataset_path = options["dataset"]
        test_size = options["test_size"]
        output_path = Path(options["output"])

        # -------------------------------------------------
        # LOAD
        # -------------------------------------------------

        df = pd.read_csv(dataset_path)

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

        missing_columns = [
            column
            for column in FEATURES
            if column not in df.columns
        ]

        if missing_columns:
            raise ValueError(
                "Missing feature columns: "
                + ", ".join(missing_columns)
            )

        # -------------------------------------------------
        # TEMPORAL SPLIT
        # -------------------------------------------------

        split_index = int(
            len(df) * (1 - test_size)
        )

        train = df.iloc[
            :split_index
        ].copy()

        test = df.iloc[
            split_index:
        ].copy()

        X_train = train[FEATURES]
        y_train = train["target_result"]

        X_test = test[FEATURES]
        y_test = test["target_result"]

        # -------------------------------------------------
        # DATA INFO
        # -------------------------------------------------

        self.stdout.write("")
        self.stdout.write("=" * 70)
        self.stdout.write("1X2 BASELINE")
        self.stdout.write("=" * 70)

        self.stdout.write(
            f"Dataset rows:    {len(df)}"
        )

        self.stdout.write(
            f"Features:        {len(FEATURES)}"
        )

        self.stdout.write(
            f"Train rows:      {len(train)}"
        )

        self.stdout.write(
            f"Test rows:       {len(test)}"
        )

        self.stdout.write(
            f"Train period:    "
            f"{train['start_timestamp'].min()} "
            f"-> "
            f"{train['start_timestamp'].max()}"
        )

        self.stdout.write(
            f"Test period:     "
            f"{test['start_timestamp'].min()} "
            f"-> "
            f"{test['start_timestamp'].max()}"
        )

        # -------------------------------------------------
        # MISSINGNESS
        # -------------------------------------------------

        missing = (
            X_train
            .isna()
            .mean()
            .sort_values(
                ascending=False
            )
        )

        self.stdout.write("")
        self.stdout.write(
            "TOP FEATURE MISSINGNESS"
        )
        self.stdout.write("-" * 70)

        for feature, rate in missing.head(10).items():
            self.stdout.write(
                f"{feature:45s} "
                f"{rate * 100:6.2f}%"
            )

        # -------------------------------------------------
        # PIPELINE
        # -------------------------------------------------

        numeric_transformer = Pipeline([
            (
                "imputer",
                SimpleImputer(
                    strategy="median"
                ),
            ),
            (
                "scaler",
                StandardScaler(),
            ),
        ])

        preprocessor = ColumnTransformer([
            (
                "numeric",
                numeric_transformer,
                FEATURES,
            )
        ])

        classifier = LogisticRegression(
            max_iter=5000,
            C=0.5,
        )

        pipeline = Pipeline([
            (
                "preprocessor",
                preprocessor,
            ),
            (
                "classifier",
                classifier,
            ),
        ])

        # -------------------------------------------------
        # TRAIN
        # -------------------------------------------------

        pipeline.fit(
            X_train,
            y_train,
        )

        predictions = pipeline.predict(
            X_test
        )

        probabilities = pipeline.predict_proba(
            X_test
        )

        classes = list(
            pipeline
            .named_steps["classifier"]
            .classes_
        )

        # -------------------------------------------------
        # METRICS
        # -------------------------------------------------

        accuracy = accuracy_score(
            y_test,
            predictions,
        )

        balanced_accuracy = (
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

        # Multiclass Brier score
        class_to_index = {
            label: index
            for index, label in enumerate(
                classes
            )
        }

        y_onehot = np.zeros_like(
            probabilities
        )

        for row_index, label in enumerate(
            y_test
        ):
            y_onehot[
                row_index,
                class_to_index[label],
            ] = 1.0

        brier = np.mean(
            np.sum(
                (
                    probabilities
                    - y_onehot
                ) ** 2,
                axis=1,
            )
        )

        # -------------------------------------------------
        # MAJORITY BASELINE
        # -------------------------------------------------

        majority_class = (
            y_train
            .value_counts()
            .idxmax()
        )

        majority_predictions = np.full(
            len(y_test),
            majority_class,
        )

        majority_accuracy = (
            accuracy_score(
                y_test,
                majority_predictions,
            )
        )

        # -------------------------------------------------
        # OUTPUT
        # -------------------------------------------------

        self.stdout.write("")
        self.stdout.write(
            "TARGET DISTRIBUTION"
        )
        self.stdout.write("-" * 70)

        self.stdout.write(
            str(
                y_train
                .value_counts(
                    normalize=True
                )
                .round(4)
            )
        )

        self.stdout.write("")
        self.stdout.write(
            "RESULTS"
        )
        self.stdout.write("-" * 70)

        self.stdout.write(
            f"Majority class:      "
            f"{majority_class}"
        )

        self.stdout.write(
            f"Majority accuracy:   "
            f"{majority_accuracy:.4f}"
        )

        self.stdout.write(
            f"Model accuracy:      "
            f"{accuracy:.4f}"
        )

        self.stdout.write(
            f"Balanced accuracy:   "
            f"{balanced_accuracy:.4f}"
        )

        self.stdout.write(
            f"Log loss:            "
            f"{loss:.4f}"
        )

        self.stdout.write(
            f"Brier score:         "
            f"{brier:.4f}"
        )

        self.stdout.write("")
        self.stdout.write(
            "CONFUSION MATRIX"
        )
        self.stdout.write("-" * 70)

        labels = [
            "H",
            "D",
            "A",
        ]

        matrix = confusion_matrix(
            y_test,
            predictions,
            labels=labels,
        )

        self.stdout.write(
            "        predicted"
        )
        self.stdout.write(
            "         H    D    A"
        )

        for label, row in zip(
            labels,
            matrix,
        ):
            self.stdout.write(
                f"actual {label} "
                f"{row[0]:4d} "
                f"{row[1]:4d} "
                f"{row[2]:4d}"
            )

        self.stdout.write("")
        self.stdout.write(
            "CLASSIFICATION REPORT"
        )
        self.stdout.write("-" * 70)

        self.stdout.write(
            classification_report(
                y_test,
                predictions,
                labels=labels,
                zero_division=0,
            )
        )

        # -------------------------------------------------
        # SAVE
        # -------------------------------------------------

        output_path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        joblib.dump(
            {
                "pipeline": pipeline,
                "features": FEATURES,
                "classes": classes,
                "train_until": (
                    train[
                        "start_timestamp"
                    ].max()
                ),
                "metrics": {
                    "accuracy": accuracy,
                    "balanced_accuracy": (
                        balanced_accuracy
                    ),
                    "log_loss": loss,
                    "brier": brier,
                    "majority_accuracy": (
                        majority_accuracy
                    ),
                },
            },
            output_path,
        )

        self.stdout.write("")
        self.stdout.write(
            f"Model saved: {output_path}"
        )
