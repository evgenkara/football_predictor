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
from football.services.online_strength import (
    OnlineStrengthPredictor,
)


ELO_FEATURES = [
    "elo_diff",
    "elo_expected_home",
]

DISPLAY_LABELS = [
    "H",
    "D",
    "A",
]

ONLINE_LR = 0.05


def multiclass_brier(
    y_true,
    probabilities,
    classes,
):
    class_to_index = {
        label: index
        for index, label in enumerate(classes)
    }

    probabilities = np.asarray(
        probabilities
    )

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

    help = (
        "Compare Elo, Poisson, Online Strength "
        "and fixed ensembles"
    )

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

        tournament_id = (
            options["tournament"]
        )

        # =========================================
        # DATASETS
        # =========================================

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

        # =========================================
        # ELO LOGISTIC MODEL
        # =========================================

        elo_model = Pipeline([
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

        elo_model.fit(
            train[ELO_FEATURES],
            train["target_result"],
        )

        elo_probability_rows = (
            elo_model.predict_proba(
                test[ELO_FEATURES]
            )
        )

        classes = list(
            elo_model
            .named_steps["model"]
            .classes_
        )

        # =========================================
        # DATABASE MATCHES
        # =========================================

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

        # =========================================
        # POISSON
        # =========================================

        poisson = PoissonPredictor(
            tournament_id=tournament_id,
            decay=1.0,
        )

        # =========================================
        # ONLINE STRENGTH
        # =========================================

        online = OnlineStrengthPredictor(
            learning_rate=ONLINE_LR
        )

        first_test_time = (
            test["start_timestamp"].min()
        )

        bootstrap = list(
            Match.objects
            .filter(
                tournament__sofascore_id=(
                    tournament_id
                ),
                status="finished",
                start_timestamp__lt=(
                    first_test_time
                ),
                home_score__isnull=False,
                away_score__isnull=False,
            )
            .order_by(
                "start_timestamp"
            )
        )

        for match in bootstrap:

            online.update(
                match.home_team_id,
                match.away_team_id,
                match.home_score,
                match.away_score,
            )

        self.stdout.write(
            f"Online bootstrap: "
            f"{len(bootstrap)} matches"
        )

        # =========================================
        # RESULT STORAGE
        # =========================================

        model_names = [
            "ELO",
            "POISSON",
            "ONLINE",
            "ELO_POISSON_50_50",
            "ELO_ONLINE_50_50",
            "POISSON_ONLINE_50_50",
            "ALL_1_3",
        ]

        probabilities = {
            name: []
            for name in model_names
        }

        predictions = {
            name: []
            for name in model_names
        }

        y_true = []

        skipped = 0

        # =========================================
        # TEST SEASON
        # =========================================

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

            # -------------------------------------
            # ELO
            # -------------------------------------

            elo_row = (
                elo_probability_rows[
                    position
                ]
            )

            elo_map = {
                class_name:
                    elo_row[index]
                for index, class_name
                in enumerate(classes)
            }

            # -------------------------------------
            # POISSON
            # -------------------------------------

            poisson_result = (
                poisson.predict(
                    match
                )
            )

            if poisson_result is None:

                online.update(
                    match.home_team_id,
                    match.away_team_id,
                    match.home_score,
                    match.away_score,
                )

                skipped += 1
                continue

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

            # -------------------------------------
            # ONLINE STRENGTH
            # -------------------------------------

            online_result = (
                online.predict(
                    match.home_team_id,
                    match.away_team_id,
                )
            )

            online_map = {
                "H": online_result[
                    "p_home"
                ],
                "D": online_result[
                    "p_draw"
                ],
                "A": online_result[
                    "p_away"
                ],
            }

            # -------------------------------------
            # FIXED ENSEMBLES
            # -------------------------------------

            elo_poisson_map = {
                label: (
                    0.5 * elo_map[label]
                    + 0.5 * poisson_map[label]
                )
                for label
                in DISPLAY_LABELS
            }

            elo_online_map = {
                label: (
                    0.5 * elo_map[label]
                    + 0.5 * online_map[label]
                )
                for label
                in DISPLAY_LABELS
            }

            poisson_online_map = {
                label: (
                    0.5 * poisson_map[label]
                    + 0.5 * online_map[label]
                )
                for label
                in DISPLAY_LABELS
            }

            all_map = {
                label: (
                    (
                        elo_map[label]
                        + poisson_map[label]
                        + online_map[label]
                    )
                    / 3.0
                )
                for label
                in DISPLAY_LABELS
            }

            maps = {
                "ELO":
                    elo_map,

                "POISSON":
                    poisson_map,

                "ONLINE":
                    online_map,

                "ELO_POISSON_50_50":
                    elo_poisson_map,

                "ELO_ONLINE_50_50":
                    elo_online_map,

                "POISSON_ONLINE_50_50":
                    poisson_online_map,

                "ALL_1_3":
                    all_map,
            }

            actual = (
                row.target_result
            )

            y_true.append(
                actual
            )

            # -------------------------------------
            # SAVE RESULTS
            # -------------------------------------

            for (
                model_name,
                prob_map,
            ) in maps.items():

                probabilities[
                    model_name
                ].append([
                    prob_map[label]
                    for label in classes
                ])

                predictions[
                    model_name
                ].append(
                    max(
                        prob_map,
                        key=prob_map.get,
                    )
                )

            # -------------------------------------
            # ONLINE UPDATE AFTER PREDICTION
            # -------------------------------------

            online.update(
                match.home_team_id,
                match.away_team_id,
                match.home_score,
                match.away_score,
            )

            if (
                position + 1
            ) % 50 == 0:

                self.stdout.write(
                    f"Processed "
                    f"{position + 1}/"
                    f"{len(test)}"
                )

        # =========================================
        # OUTPUT
        # =========================================

        self.stdout.write("")
        self.stdout.write(
            "=" * 96
        )

        self.stdout.write(
            "ALL 1X2 ENSEMBLES"
        )

        self.stdout.write(
            "=" * 96
        )

        self.stdout.write(
            f"Matches: {len(y_true)}"
        )

        self.stdout.write(
            f"Skipped: {skipped}"
        )

        self.stdout.write("")

        self.stdout.write(
            f"{'MODEL':26s} "
            f"{'ACC':>9s} "
            f"{'BAL ACC':>9s} "
            f"{'LOGLOSS':>10s} "
            f"{'BRIER':>10s} "
            f"{'PRED D':>8s}"
        )

        self.stdout.write(
            "-" * 96
        )

        for model_name in model_names:

            model_probs = np.asarray(
                probabilities[
                    model_name
                ]
            )

            model_predictions = (
                predictions[
                    model_name
                ]
            )

            accuracy = accuracy_score(
                y_true,
                model_predictions,
            )

            balanced = (
                balanced_accuracy_score(
                    y_true,
                    model_predictions,
                )
            )

            loss = log_loss(
                y_true,
                model_probs,
                labels=classes,
            )

            brier = multiclass_brier(
                y_true,
                model_probs,
                classes,
            )

            draws = sum(
                prediction == "D"
                for prediction
                in model_predictions
            )

            self.stdout.write(
                f"{model_name:26s} "
                f"{accuracy:9.4f} "
                f"{balanced:9.4f} "
                f"{loss:10.4f} "
                f"{brier:10.4f} "
                f"{draws:8d}"
            )

        # =========================================
        # BEST CURRENT ENSEMBLE CONFUSION
        # =========================================

        matrix = confusion_matrix(
            y_true,
            predictions[
                "ALL_1_3"
            ],
            labels=DISPLAY_LABELS,
        )

        self.stdout.write("")
        self.stdout.write(
            "ALL_1_3 CONFUSION MATRIX"
        )

        self.stdout.write(
            "-" * 96
        )

        self.stdout.write(
            "             predicted"
        )

        self.stdout.write(
            "              H    D    A"
        )

        for label, matrix_row in zip(
            DISPLAY_LABELS,
            matrix,
        ):

            self.stdout.write(
                f"actual {label} "
                f"{matrix_row[0]:6d} "
                f"{matrix_row[1]:4d} "
                f"{matrix_row[2]:4d}"
            )
