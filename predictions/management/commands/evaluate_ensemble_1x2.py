import numpy as np
import pandas as pd

from django.core.management.base import BaseCommand

from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    accuracy_score,
    balanced_accuracy_score,
    confusion_matrix,
    log_loss,
)
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from football.models import Match
from football.services.poisson import PoissonPredictor
from football.services.dixon_coles import adjust_1x2


ELO_FEATURES = [
    "elo_diff",
    "elo_expected_home",
]

DISPLAY_LABELS = [
    "H",
    "D",
    "A",
]

DC_RHO = -0.03

def multiclass_brier(
    y_true,
    probabilities,
    classes,
):
    class_to_index = {
        label: index
        for index, label in enumerate(classes)
    }

    onehot = np.zeros_like(
        probabilities
    )

    for row_index, label in enumerate(
        y_true
    ):
        onehot[
            row_index,
            class_to_index[label],
        ] = 1.0

    return np.mean(
        np.sum(
            (probabilities - onehot) ** 2,
            axis=1,
        )
    )


class Command(BaseCommand):

    help = "Compare Elo, Poisson and fixed 50/50 ensemble"

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--train",
            required=True,
        )

        parser.add_argument(
            "--test",
            required=True,
        )

        parser.add_argument(
            "--tournament",
            type=int,
            required=True,
        )

    def handle(
        self,
        *args,
        **options,
    ):

        # =================================================
        # DATA
        # =================================================
        
        train = pd.read_csv(
            options["train"]
        )

        test = pd.read_csv(
            options["test"]
        )

        for df in (
            train,
            test,
        ):
            df["start_timestamp"] = pd.to_datetime(
                df["start_timestamp"],
                utc=True,
            )

            df.sort_values(
                "start_timestamp",
                inplace=True,
            )

            df.reset_index(
                drop=True,
                inplace=True,
            )

        train = train[
            train["target_result"].isin(
                DISPLAY_LABELS
            )
        ].copy()

        test = test[
            test["target_result"].isin(
                DISPLAY_LABELS
            )
        ].copy()

        # =================================================
        # ELO MODEL
        # =================================================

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
            train[ELO_FEATURES],
            train["target_result"],
        )

        elo_probabilities_all = (
            pipeline.predict_proba(
                test[ELO_FEATURES]
            )
        )

        classes = list(
            pipeline
            .named_steps["model"]
            .classes_
        )

        # =================================================
        # MATCHES
        # =================================================

        match_ids = (
            test["sofascore_id"]
            .astype(int)
            .tolist()
        )

        match_map = {
            match.sofascore_id: match
            for match in (
                Match.objects
                .filter(
                    sofascore_id__in=match_ids
                )
                .select_related(
                    "home_team",
                    "away_team",
                )
            )
        }

        poisson = PoissonPredictor(
            tournament_id=options[
                "tournament"
            ]
        )

        # =================================================
        # COLLECTION
        # =================================================

        dc_probs = []
        dc_ensemble_probs = []

        dc_predictions = []
        dc_ensemble_predictions = []
        y_true = []

        elo_probs = []
        poisson_probs = []
        ensemble_probs = []

        elo_predictions = []
        poisson_predictions = []
        ensemble_predictions = []

        skipped = 0

        for position, row in enumerate(
            test.itertuples(
                index=False
            )
        ):

            sofascore_id = int(
                row.sofascore_id
            )

            match = match_map.get(
                sofascore_id
            )

            if match is None:
                skipped += 1
                continue

            poisson_result = (
                poisson.predict(
                    match
                )
            )

            if poisson_result is None:
                skipped += 1
                continue

            # ---------------------------------------------
            # ELO probabilities
            # ---------------------------------------------

            elo_row = (
                elo_probabilities_all[
                    position
                ]
            )

            elo_map = {
                class_name: elo_row[index]
                for index, class_name
                in enumerate(classes)
            }

            # ---------------------------------------------
            # POISSON probabilities
            # ---------------------------------------------

            poisson_map = {
                "H": poisson_result[
                    "p_home"
                ],
                "D": poisson_result[
                    "p_draw"
                ],
                "A": poisson_result[
                    "p_away"
                ],
            }

            dc_result = adjust_1x2(
                lambda_home=poisson_result[
                    "lambda_home"
                ],
                lambda_away=poisson_result[
                    "lambda_away"
                ],
                p_home=poisson_result[
                    "p_home"
                ],
                p_draw=poisson_result[
                    "p_draw"
                ],
                p_away=poisson_result[
                    "p_away"
                ],
                rho=DC_RHO,
            )

            dc_map = {
                "H": dc_result["p_home"],
                "D": dc_result["p_draw"],
                "A": dc_result["p_away"],
            }

            # ---------------------------------------------
            # FIXED 50/50 ENSEMBLE
            # ---------------------------------------------

            ensemble_map = {
                label: (
                    0.5 * elo_map[label]
                    + 0.5 * poisson_map[label]
                )
                for label in DISPLAY_LABELS
            }

            dc_ensemble_map = {
                label: (
                    0.5 * elo_map[label]
                    + 0.5 * dc_map[label]
                )
                for label in DISPLAY_LABELS
            }

            actual = row.target_result

            y_true.append(
                actual
            )

            elo_probs.append([
                elo_map[label]
                for label in classes
            ])

            poisson_probs.append([
                poisson_map[label]
                for label in classes
            ])

            dc_probs.append([
                dc_map[label]
                for label in classes
            ])

            ensemble_probs.append([
                ensemble_map[label]
                for label in classes
            ])

            dc_ensemble_probs.append([
                dc_ensemble_map[label]
                for label in classes
            ])

            elo_predictions.append(
                max(
                    elo_map,
                    key=elo_map.get,
                )
            )

            poisson_predictions.append(
                max(
                    poisson_map,
                    key=poisson_map.get,
                )
            )

            dc_predictions.append(
                max(
                    dc_map,
                    key=dc_map.get,
                )
            )

            ensemble_predictions.append(
                max(
                    ensemble_map,
                    key=ensemble_map.get,
                )
            )

            dc_ensemble_predictions.append(
                max(
                    dc_ensemble_map,
                    key=dc_ensemble_map.get,
                )
            )

            if (
                position + 1
            ) % 50 == 0:
                self.stdout.write(
                    f"Processed "
                    f"{position + 1}/"
                    f"{len(test)}"
                )

        # =================================================
        # EVALUATION
        # =================================================

        models = {
            "ELO": (
                elo_predictions,
                np.asarray(elo_probs),
            ),

            "POISSON": (
                poisson_predictions,
                np.asarray(poisson_probs),
            ),

            "DIXON_COLES": (
                dc_predictions,
                np.asarray(dc_probs),
            ),

            "ENSEMBLE_50_50": (
                ensemble_predictions,
                np.asarray(
                    ensemble_probs
                ),
            ),

            "ELO_DC_50_50": (
                dc_ensemble_predictions,
                np.asarray(
                    dc_ensemble_probs
                ),
            ),
        }

        self.stdout.write("")
        self.stdout.write(
            "=" * 88
        )
        self.stdout.write(
            "ELO + POISSON ENSEMBLE"
        )
        self.stdout.write(
            "=" * 88
        )

        self.stdout.write(
            f"Matches: {len(y_true)}"
        )

        self.stdout.write(
            f"Skipped: {skipped}"
        )

        self.stdout.write("")

        self.stdout.write(
            f"{'MODEL':20s} "
            f"{'ACC':>9s} "
            f"{'BAL ACC':>9s} "
            f"{'LOGLOSS':>10s} "
            f"{'BRIER':>10s} "
            f"{'PRED D':>8s}"
        )

        self.stdout.write(
            "-" * 88
        )

        results = {}

        for (
            model_name,
            (
                predictions,
                probabilities,
            ),
        ) in models.items():

            accuracy = (
                accuracy_score(
                    y_true,
                    predictions,
                )
            )

            balanced = (
                balanced_accuracy_score(
                    y_true,
                    predictions,
                )
            )

            loss = log_loss(
                y_true,
                probabilities,
                labels=classes,
            )

            brier = multiclass_brier(
                y_true,
                probabilities,
                classes,
            )

            predicted_draws = sum(
                prediction == "D"
                for prediction
                in predictions
            )

            results[
                model_name
            ] = {
                "accuracy": accuracy,
                "balanced": balanced,
                "log_loss": loss,
                "brier": brier,
                "predicted_draws":
                    predicted_draws,
            }

            self.stdout.write(
                f"{model_name:20s} "
                f"{accuracy:9.4f} "
                f"{balanced:9.4f} "
                f"{loss:10.4f} "
                f"{brier:10.4f} "
                f"{predicted_draws:8d}"
            )

        # =================================================
        # ENSEMBLE CONFUSION MATRIX
        # =================================================

        matrix = confusion_matrix(
            y_true,
            ensemble_predictions,
            labels=DISPLAY_LABELS,
        )

        self.stdout.write("")
        self.stdout.write(
            "ENSEMBLE CONFUSION MATRIX"
        )

        self.stdout.write(
            "-" * 88
        )

        self.stdout.write(
            "             predicted"
        )

        self.stdout.write(
            "              H    D    A"
        )

        for label, row in zip(
            DISPLAY_LABELS,
            matrix,
        ):
            self.stdout.write(
                f"actual {label} "
                f"{row[0]:6d} "
                f"{row[1]:4d} "
                f"{row[2]:4d}"
            )
