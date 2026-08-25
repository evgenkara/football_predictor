import numpy as np

from django.core.management.base import BaseCommand

from sklearn.metrics import (
    accuracy_score,
    balanced_accuracy_score,
    confusion_matrix,
    log_loss,
)

from football.models import Match
from football.services.online_strength import (
    OnlineStrengthPredictor,
)


LEARNING_RATE = 0.05

PROBABILITY_LABELS = [
    "A",
    "D",
    "H",
]

DISPLAY_LABELS = [
    "H",
    "D",
    "A",
]


def multiclass_brier(
    y_true,
    probabilities,
):
    class_to_index = {
        label: index
        for index, label
        in enumerate(
            PROBABILITY_LABELS
        )
    }

    probabilities = np.asarray(
        probabilities
    )

    onehot = np.zeros_like(
        probabilities
    )

    for index, label in enumerate(
        y_true
    ):
        onehot[
            index,
            class_to_index[label],
        ] = 1.0

    return np.mean(
        np.sum(
            (
                probabilities
                - onehot
            ) ** 2,
            axis=1,
        )
    )


class Command(BaseCommand):

    help = (
        "Evaluate fixed online strength "
        "model on one season"
    )

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--tournament",
            type=int,
            required=True,
        )

        parser.add_argument(
            "--season",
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

        season_id = (
            options["season"]
        )

        # =========================================
        # TARGET SEASON
        # =========================================

        target_matches = list(
            Match.objects
            .filter(
                tournament__sofascore_id=(
                    tournament_id
                ),
                season__sofascore_id=(
                    season_id
                ),
                status="finished",
                home_score__isnull=False,
                away_score__isnull=False,
            )
            .select_related(
                "home_team",
                "away_team",
            )
            .order_by(
                "start_timestamp"
            )
        )

        if not target_matches:
            self.stdout.write(
                "No matches found."
            )
            return

        first_match = (
            target_matches[0]
        )

        # =========================================
        # BOOTSTRAP HISTORY
        # =========================================

        history = list(
            Match.objects
            .filter(
                tournament__sofascore_id=(
                    tournament_id
                ),
                status="finished",
                start_timestamp__lt=(
                    first_match.start_timestamp
                ),
                home_score__isnull=False,
                away_score__isnull=False,
            )
            .order_by(
                "start_timestamp"
            )
        )

        model = OnlineStrengthPredictor(
            learning_rate=LEARNING_RATE
        )

        for match in history:

            model.update(
                match.home_team_id,
                match.away_team_id,
                match.home_score,
                match.away_score,
            )

        # =========================================
        # EVALUATION
        # =========================================

        y_true = []
        y_pred = []
        probabilities = []

        lambda_home_values = []
        lambda_away_values = []

        for index, match in enumerate(
            target_matches,
            start=1,
        ):

            # -------------------------------------
            # Prediction BEFORE update
            # -------------------------------------

            result = model.predict(
                match.home_team_id,
                match.away_team_id,
            )

            prob_map = {
                "H": result["p_home"],
                "D": result["p_draw"],
                "A": result["p_away"],
            }

            predicted = max(
                prob_map,
                key=prob_map.get,
            )

            if (
                match.home_score
                > match.away_score
            ):
                actual = "H"

            elif (
                match.home_score
                < match.away_score
            ):
                actual = "A"

            else:
                actual = "D"

            y_true.append(
                actual
            )

            y_pred.append(
                predicted
            )

            probabilities.append([
                prob_map["A"],
                prob_map["D"],
                prob_map["H"],
            ])

            lambda_home_values.append(
                result["lambda_home"]
            )

            lambda_away_values.append(
                result["lambda_away"]
            )

            # -------------------------------------
            # Update AFTER prediction
            # -------------------------------------

            model.update(
                match.home_team_id,
                match.away_team_id,
                match.home_score,
                match.away_score,
            )

            if index % 50 == 0:
                self.stdout.write(
                    f"Processed "
                    f"{index}/"
                    f"{len(target_matches)}"
                )

        # =========================================
        # METRICS
        # =========================================

        accuracy = accuracy_score(
            y_true,
            y_pred,
        )

        balanced = (
            balanced_accuracy_score(
                y_true,
                y_pred,
            )
        )

        loss = log_loss(
            y_true,
            probabilities,
            labels=PROBABILITY_LABELS,
        )

        brier = multiclass_brier(
            y_true,
            probabilities,
        )

        matrix = confusion_matrix(
            y_true,
            y_pred,
            labels=DISPLAY_LABELS,
        )

        predicted_draws = sum(
            prediction == "D"
            for prediction in y_pred
        )

        # =========================================
        # OUTPUT
        # =========================================

        self.stdout.write("")
        self.stdout.write(
            "=" * 72
        )

        self.stdout.write(
            "ONLINE STRENGTH EVALUATION"
        )

        self.stdout.write(
            "=" * 72
        )

        self.stdout.write(
            f"Learning rate:       "
            f"{LEARNING_RATE:.3f}"
        )

        self.stdout.write(
            f"Bootstrap matches:   "
            f"{len(history)}"
        )

        self.stdout.write(
            f"Test matches:        "
            f"{len(target_matches)}"
        )

        self.stdout.write("")

        self.stdout.write(
            f"Accuracy:            "
            f"{accuracy:.4f}"
        )

        self.stdout.write(
            f"Balanced accuracy:   "
            f"{balanced:.4f}"
        )

        self.stdout.write(
            f"Log loss:            "
            f"{loss:.4f}"
        )

        self.stdout.write(
            f"Brier:               "
            f"{brier:.4f}"
        )

        self.stdout.write(
            f"Predicted draws:     "
            f"{predicted_draws}"
        )

        self.stdout.write("")

        self.stdout.write(
            f"Average lambda home: "
            f"{np.mean(lambda_home_values):.4f}"
        )

        self.stdout.write(
            f"Average lambda away: "
            f"{np.mean(lambda_away_values):.4f}"
        )

        self.stdout.write("")

        self.stdout.write(
            "CONFUSION MATRIX"
        )

        self.stdout.write(
            "-" * 72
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
