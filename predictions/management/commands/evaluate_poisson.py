import math

import numpy as np

from django.core.management.base import BaseCommand
from sklearn.metrics import (
    accuracy_score,
    balanced_accuracy_score,
    confusion_matrix,
    log_loss,
)

from football.models import Match
from football.services.poisson import PoissonPredictor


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


def binary_log_loss(y_true, probabilities):
    eps = 1e-15

    probabilities = np.clip(
        np.asarray(probabilities),
        eps,
        1 - eps,
    )

    y_true = np.asarray(y_true)

    return -np.mean(
        y_true * np.log(probabilities)
        + (1 - y_true)
        * np.log(1 - probabilities)
    )


def binary_brier(y_true, probabilities):
    y_true = np.asarray(y_true)
    probabilities = np.asarray(probabilities)

    return np.mean(
        (probabilities - y_true) ** 2
    )


class Command(BaseCommand):
    help = "Evaluate Poisson model on one season"

    def add_arguments(self, parser):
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

    def handle(self, *args, **options):

        tournament_id = options["tournament"]
        season_id = options["season"]

        matches = list(
            Match.objects
            .filter(
                tournament__sofascore_id=tournament_id,
                season__sofascore_id=season_id,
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

        predictor = PoissonPredictor(
            tournament_id=tournament_id
        )

        y_true = []
        y_pred = []
        probabilities = []

        over25_true = []
        over25_prob = []

        btts_true = []
        btts_prob = []

        home15_true = []
        home15_prob = []

        away15_true = []
        away15_prob = []

        skipped = 0

        for index, match in enumerate(
            matches,
            start=1,
        ):

            prediction = predictor.predict(
                match
            )

            if prediction is None:
                skipped += 1
                continue

            # ---------------------------------
            # Actual 1X2
            # ---------------------------------

            if match.home_score > match.away_score:
                actual = "H"

            elif match.home_score < match.away_score:
                actual = "A"

            else:
                actual = "D"


            prob_map = {
                "H": prediction["p_home"],
                "D": prediction["p_draw"],
                "A": prediction["p_away"],
            }


            predicted = max(
                prob_map,
                key=prob_map.get,
            )


            # Actual / predicted classes
            y_true.append(
                actual
            )

            y_pred.append(
                predicted
            )


            # sklearn log_loss expects string classes
            # in lexicographical order:
            #
            # A, D, H
            #
            probabilities.append([
                prob_map["A"],
                prob_map["D"],
                prob_map["H"],
            ])

            # ---------------------------------
            # Totals / BTTS
            # ---------------------------------

            total_goals = (
                match.home_score
                + match.away_score
            )

            over25_true.append(
                int(total_goals > 2.5)
            )

            over25_prob.append(
                prediction["p_over_2_5"]
            )

            btts_true.append(
                int(
                    match.home_score > 0
                    and match.away_score > 0
                )
            )

            btts_prob.append(
                prediction["p_btts"]
            )

            home15_true.append(
                int(match.home_score > 1.5)
            )

            home15_prob.append(
                prediction["p_home_over_1_5"]
            )

            away15_true.append(
                int(match.away_score > 1.5)
            )

            away15_prob.append(
                prediction["p_away_over_1_5"]
            )

            if index % 50 == 0:
                self.stdout.write(
                    f"Processed {index}/{len(matches)}"
                )

        # =========================================
        # 1X2
        # =========================================

        accuracy = accuracy_score(
            y_true,
            y_pred,
        )

        balanced = balanced_accuracy_score(
            y_true,
            y_pred,
        )

        PROBABILITY_LABELS = [
            "A",
            "D",
            "H",
        ]

        loss = log_loss(
            y_true,
            probabilities,
            labels=PROBABILITY_LABELS,
        )

        DISPLAY_LABELS = [
            "H",
            "D",
            "A",
        ]

        matrix = confusion_matrix(
            y_true,
            y_pred,
            labels=DISPLAY_LABELS,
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

        # =========================================
        # OUTPUT
        # =========================================

        self.stdout.write("")
        self.stdout.write("=" * 72)
        self.stdout.write("POISSON EVALUATION")
        self.stdout.write("=" * 72)

        self.stdout.write(
            f"Matches:            {len(y_true)}"
        )

        self.stdout.write(
            f"Skipped:            {skipped}"
        )

        self.stdout.write("")
        self.stdout.write("1X2")
        self.stdout.write("-" * 72)

        self.stdout.write(
            f"Accuracy:           {accuracy:.4f}"
        )

        self.stdout.write(
            f"Balanced accuracy:  {balanced:.4f}"
        )

        self.stdout.write(
            f"Log loss:           {loss:.4f}"
        )

        self.stdout.write("")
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

        # =========================================
        # MARKETS
        # =========================================

        markets = [
            (
                "Over 2.5",
                over25_true,
                over25_prob,
            ),
            (
                "BTTS",
                btts_true,
                btts_prob,
            ),
            (
                "Home over 1.5",
                home15_true,
                home15_prob,
            ),
            (
                "Away over 1.5",
                away15_true,
                away15_prob,
            ),
        ]

        self.stdout.write("")
        self.stdout.write("MARKETS")
        self.stdout.write("-" * 72)

        

        self.stdout.write(
                        f"{'MARKET':20s} "
                        f"{'RATE':>8s} "
                        f"{'LL':>8s} "
                        f"{'BASE LL':>8s} "
                        f"{'ACC':>8s} "
                        f"{'BASE ACC':>9s}"
                    )

        for (
            name,
            targets,
            probs,
        ) in markets:

            binary_predictions = [
                int(p >= 0.5)
                for p in probs
            ]

            market_accuracy = (
                accuracy_score(
                    targets,
                    binary_predictions,
                )
            )

            market_loss = (
                binary_log_loss(
                    targets,
                    probs,
                )
            )

            market_brier = (
                binary_brier(
                    targets,
                    probs,
                )
            )

            prevalence = np.mean(
                targets
            )

            majority_value = int(
                prevalence >= 0.5
            )

            baseline_predictions = [
                majority_value
                for _ in targets
            ]

            baseline_accuracy = (
                accuracy_score(
                    targets,
                    baseline_predictions,
                )
            )

            baseline_probability = np.clip(
                prevalence,
                1e-15,
                1 - 1e-15,
            )

            baseline_probs = [
                baseline_probability
                for _ in targets
            ]

            baseline_loss = binary_log_loss(
                targets,
                baseline_probs,
            )

            

            self.stdout.write(
                f"{name:20s} "
                f"{prevalence:8.4f} "
                f"{market_loss:8.4f} "
                f"{baseline_loss:8.4f} "
                f"{market_accuracy:8.4f} "
                f"{baseline_accuracy:9.4f}"
            )
