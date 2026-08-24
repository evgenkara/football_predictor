import numpy as np
import pandas as pd

from django.core.management.base import BaseCommand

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


FEATURES = [
    "elo_diff",
    "elo_expected_home",
]


class Command(BaseCommand):

    help = "Out-of-time 1X2 evaluation"

    def add_arguments(self, parser):
        parser.add_argument(
            "--train",
            required=True,
        )

        parser.add_argument(
            "--test",
            required=True,
        )

    def handle(self, *args, **options):

        train = pd.read_csv(
            options["train"]
        )

        test = pd.read_csv(
            options["test"]
        )

        for df in (train, test):
            df["start_timestamp"] = pd.to_datetime(
                df["start_timestamp"],
                utc=True,
            )

            df.sort_values(
                "start_timestamp",
                inplace=True,
            )

        train = train[
            train["target_result"].isin(
                ["H", "D", "A"]
            )
        ].copy()

        test = test[
            test["target_result"].isin(
                ["H", "D", "A"]
            )
        ].copy()

        X_train = train[FEATURES]
        y_train = train["target_result"]

        X_test = test[FEATURES]
        y_test = test["target_result"]

        pipeline = Pipeline([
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

        predictions = pipeline.predict(
            X_test
        )

        probabilities = pipeline.predict_proba(
            X_test
        )

        classes = list(
            pipeline
            .named_steps["model"]
            .classes_
        )

        # -----------------------------------------
        # MODEL
        # -----------------------------------------

        accuracy = accuracy_score(
            y_test,
            predictions,
        )

        balanced = balanced_accuracy_score(
            y_test,
            predictions,
        )

        loss = log_loss(
            y_test,
            probabilities,
            labels=classes,
        )

        # -----------------------------------------
        # BASELINE 1 — majority class
        # -----------------------------------------

        majority_class = (
            y_train
            .value_counts()
            .idxmax()
        )

        majority_predictions = np.full(
            len(y_test),
            majority_class,
        )

        majority_accuracy = accuracy_score(
            y_test,
            majority_predictions,
        )

        # -----------------------------------------
        # BASELINE 2 — train class frequencies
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
                for class_name in classes
            ]
            for _ in range(len(test))
        ])

        baseline_loss = log_loss(
            y_test,
            baseline_probs,
            labels=classes,
        )

        # -----------------------------------------
        # OUTPUT
        # -----------------------------------------

        self.stdout.write("")
        self.stdout.write("=" * 72)
        self.stdout.write(
            "OUT-OF-TIME 1X2 TEST"
        )
        self.stdout.write("=" * 72)

        self.stdout.write(
            f"Train rows:   {len(train)}"
        )

        self.stdout.write(
            f"Test rows:    {len(test)}"
        )

        self.stdout.write(
            f"Train period: "
            f"{train['start_timestamp'].min().date()} "
            f"-> "
            f"{train['start_timestamp'].max().date()}"
        )

        self.stdout.write(
            f"Test period:  "
            f"{test['start_timestamp'].min().date()} "
            f"-> "
            f"{test['start_timestamp'].max().date()}"
        )

        self.stdout.write("")
        self.stdout.write("RESULTS")
        self.stdout.write("-" * 72)

        self.stdout.write(
            f"Model accuracy:       "
            f"{accuracy:.4f}"
        )

        self.stdout.write(
            f"Balanced accuracy:    "
            f"{balanced:.4f}"
        )

        self.stdout.write(
            f"Model log loss:       "
            f"{loss:.4f}"
        )

        self.stdout.write("")
        self.stdout.write(
            f"Majority accuracy:    "
            f"{majority_accuracy:.4f}"
        )

        self.stdout.write(
            f"Frequency log loss:   "
            f"{baseline_loss:.4f}"
        )

        self.stdout.write("")
        self.stdout.write(
            "CONFUSION MATRIX"
        )
        self.stdout.write("-" * 72)

        labels = ["H", "D", "A"]

        matrix = confusion_matrix(
            y_test,
            predictions,
            labels=labels,
        )

        self.stdout.write(
            "             predicted"
        )

        self.stdout.write(
            "              H    D    A"
        )

        for label, row in zip(
            labels,
            matrix,
        ):
            self.stdout.write(
                f"actual {label:1s} "
                f"{row[0]:6d} "
                f"{row[1]:4d} "
                f"{row[2]:4d}"
            )

        self.stdout.write("")
        self.stdout.write(
            "CLASSIFICATION REPORT"
        )
        self.stdout.write("-" * 72)

        self.stdout.write(
            classification_report(
                y_test,
                predictions,
                labels=labels,
                zero_division=0,
            )
        )
